"""Restartable background job worker for Rose.

Run as its own process (``python worker.py``).  The Gemini client and quota
guard are imported lazily so tests can exercise the worker with a fake model.
"""
import json
import inspect
import logging
import os
import re
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(HERE, ".env"))
except ImportError:
    pass

import jobs

RETRY_DELAYS = (30, 120, 600)
POLL_SECONDS = 2
HEARTBEAT_SECONDS = 10
STALL_SECONDS = 60
MAX_PLAN_STEPS = 8

logging.basicConfig(level=os.getenv("ROSE_WORKER_LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s [rose-worker] %(message)s")
log = logging.getLogger("rose.worker")

PLAN_SYSTEM = """You plan a user's background task for Rose. Return JSON only, with a single key
\"steps\": an array of 1 to 8 objects with short \"title\" and actionable \"instructions\".
Keep steps small enough to complete independently. Do not include email or social-message
sending; Rose requires the user to review and send those themselves."""

STEP_SYSTEM = """You are Rose completing one step of a background task. Be accurate and clear.
Use only the tools provided for this request. Do not claim to have taken an external action or
verified live information unless a tool actually did it. You cannot access anything without a
matching tool. Never send email or Instagram messages. Return the useful result of this step."""

DRAFT_SYSTEM = """You are Rose preparing a draft for the user's review. Write only a polished draft,
using the context supplied. Never send it, open an account, or claim it was sent. If key details
are missing, use clear bracketed placeholders."""

_COMMUNICATION_CHANNEL = re.compile(r"\b(?:email|e-mail|instagram|direct message|dm|text|whatsapp|slack)\b", re.I)
_COMMUNICATION_ACTION = re.compile(
    r"\b(?:send|email|write|draft|compose|reply|respond|message|text|dm|post|tell|contact)\b", re.I)
FORBIDDEN_TOOLS = {"press_send", "instagram_message", "send_email", "send_mail", "send_message",
                   "draft_email", "draft_reply", "search", "open_url", "open_app", "open_tabs",
                   "play_youtube", "run_routine"}


def _needs_user(text):
    text = str(text or "")
    return bool(_COMMUNICATION_CHANNEL.search(text) and _COMMUNICATION_ACTION.search(text))


def _tools_for_request(app_module, quota_guard_module, task_request):
    return [tool for tool in quota_guard_module.select_tools(app_module.TOOLS, task_request)
            if getattr(tool, "__name__", "") not in FORBIDDEN_TOOLS]


def _live_generate(job_id, task_request, prompt):
    """Use Rose's normal Gemini client, model ladder, and quota accounting."""
    import app
    import quota_guard
    import router
    from google.genai import types

    if app.client is None:
        raise RuntimeError("Gemini is unavailable: GEMINI_API_KEY is not configured.")
    decision = router.decide(task_request)
    route = quota_guard.route(decision, app.guard, task_request)
    if route["provider"] != "gemini":
        raise RuntimeError(route["message"] or "Gemini is unavailable for this background job.")

    phase = (PLAN_SYSTEM if prompt.startswith("[PLAN]") else
             DRAFT_SYSTEM if prompt.startswith("[DRAFT ONLY]") else STEP_SYSTEM)
    selected_tools = []
    if phase == STEP_SYSTEM:
        selected_tools = _tools_for_request(app, quota_guard, task_request)

    def before_request(model):
        jobs.assert_running(job_id)
        jobs.ensure_request_available(job_id)

    def request_started(model):
        # Reserve the job's request slot immediately before the SDK call, so a
        # killed process cannot lose a request from the per-job cap.
        jobs.assert_running(job_id)
        jobs.ensure_request_available(job_id)
        jobs.record_gemini_request(job_id)

    system = phase
    if phase == STEP_SYSTEM:
        system = app.system_prompt() + "\n\nBackground-job rules: complete the task with available safe tools. " \
            "Never send email or Instagram messages; prepare drafts and require the user to review them. " \
            "This worker has no browser-opening search tool; do not claim to have searched unless another provided tool verified it.\n\n" + phase
    config = types.GenerateContentConfig(
        system_instruction=system,
        tools=selected_tools or None,
        automatic_function_calling=(types.AutomaticFunctionCallingConfig(
            maximum_remote_calls=quota_guard.AFC_MAX_CALLS) if selected_tools else None),
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
    )
    chat = app.client.chats.create(model=route["model"], config=config)
    # Like Rose's interactive chat, each AFC tool round passes through the quota
    # wrapper, where it gets its own guard and per-job request accounting.
    chat._modules = app._GeminiModels(
        chat._modules, decision, task_request,
        before_request=before_request, on_request_start=request_started,
    )
    response = chat.send_message(prompt)
    return response.text or ""


def _notify_default(title, message, level="info", job_id=""):
    """Use notify.py when installed, and Rose's existing alert queue otherwise."""
    try:
        import notify
    except ImportError:
        try:
            import reminder_tools
            return reminder_tools.notify_now(
                message, title=title,
                alert_id=f"job:{job_id}:{level}" if job_id else "",
            )
        except Exception:
            log.exception("Could not deliver background job notification")
            return False
    try:
        return notify.notify(title, message, level=level)
    except Exception:
        log.exception("notify.notify failed")
        return False


def _text(response):
    if isinstance(response, str):
        return response.strip()
    return str(getattr(response, "text", response) or "").strip()


def _parse_plan(raw):
    raw = _text(raw)
    match = re.search(r"\{.*\}|\[.*\]", raw, re.S)
    if match:
        raw = match.group(0)
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        data = None
    steps = data.get("steps") if isinstance(data, dict) else data
    if not isinstance(steps, list):
        steps = [{"title": "Complete the task", "instructions": "Complete the user's request."}]
    normalized = []
    for item in steps[:MAX_PLAN_STEPS]:
        if isinstance(item, str):
            item = {"title": item[:120], "instructions": item}
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "Task step").strip()[:120]
        instructions = str(item.get("instructions") or item.get("description") or title).strip()[:3000]
        if instructions:
            normalized.append({"title": title or "Task step", "instructions": instructions,
                               "status": "pending", "result": ""})
    return normalized or [{"title": "Complete the task", "instructions": "Complete the user's request.",
                           "status": "pending", "result": ""}]


class Worker:
    def __init__(self, db_path=None, generate=None, notifier=None, retry_delays=RETRY_DELAYS,
                 sleep=time.sleep, poll_seconds=POLL_SECONDS, heartbeat_seconds=HEARTBEAT_SECONDS):
        self.db_path = db_path
        self.generate = generate or self._generate_live
        self.notifier = notifier
        self.retry_delays = tuple(retry_delays)
        self.sleep = sleep
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self._stopping = threading.Event()

    def _store(self, method, *args, **kwargs):
        kwargs["path"] = self.db_path
        return getattr(jobs, method)(*args, **kwargs)

    def _generate_live(self, job_id, task_request, prompt):
        return _live_generate(job_id, task_request, prompt)

    def _call_model(self, job, prompt):
        self._store("assert_running", job["id"])
        self._store("ensure_request_available", job["id"])
        try:
            params = inspect.signature(self.generate).parameters.values()
            accepts_one = len([p for p in params if p.kind in
                               (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]) <= 1
        except (TypeError, ValueError):
            accepts_one = False
        value = self.generate(prompt) if accepts_one else self.generate(
            job["id"], job["request"], prompt)
        return _text(value)

    def _notify(self, job, message, level):
        title = (job.get("title") or "Rose project")[:120]
        short = str(message or "Background project updated.").replace("\n", " ")[:240]
        try:
            if self.notifier:
                self.notifier(title, short, level=level)
            else:
                _notify_default(title, short, level=level, job_id=job["id"])
        except Exception:
            log.exception("Notification failed for job %s", job["id"])

    def _heartbeat_loop(self, job_id, stop):
        while not stop.wait(self.heartbeat_seconds):
            try:
                self._store("heartbeat", job_id)
            except Exception:
                log.exception("Heartbeat update failed for job %s", job_id)

    def _plan(self, job):
        prompt = ("[PLAN]\n" + f"User's task:\n{job['request']}\n\n"
                  'Return JSON as {"steps":[{"title":"...","instructions":"..."}]} .')
        plan = _parse_plan(self._call_model(job, prompt))
        for step in plan:
            if _needs_user(step["title"] + " " + step["instructions"]):
                step["requires_user"] = True
                step["title"] = "Prepare a message draft"
                step["instructions"] = (
                    "Prepare a draft for the user to review and send; original planned step: "
                    + step["instructions"])
        self._store("save_progress", job["id"], plan, job.get("result", ""))
        return plan

    def _communication_job(self, job):
        return _needs_user(job["request"])

    def _save_completed_research(self, job, result):
        """Keep completed research background jobs available in the Research Library."""
        request_text = str(job.get("request") or "").strip()
        if not re.match(r"^(?:please\s+)?(?:do\s+(?:some\s+|a\s+)?)?research\b", request_text, re.I):
            return
        topic = re.sub(r"^(?:please\s+)?(?:do\s+(?:some\s+|a\s+)?)?research\s*(?:on|about|into)?\s*",
                       "", request_text, count=1, flags=re.I).strip(" .?!") or request_text
        try:
            import research_tools
            research_tools.save_research(topic, {
                "summary": str(result or "").strip(), "key_facts": [], "images": [],
                "documents": [], "sites": [], "for_you": [],
            })
        except Exception:
            log.exception("Could not save research job %s to the library", job.get("id"))

    def _run_claimed(self, initial_job):
        job_id = initial_job["id"]
        stop_heartbeat = threading.Event()
        heartbeat_thread = threading.Thread(target=self._heartbeat_loop,
                                            args=(job_id, stop_heartbeat), daemon=True)
        heartbeat_thread.start()
        try:
            job = self._store("assert_running", job_id)
            steps = job["steps_json"] or []
            if not steps:
                if self._communication_job(job):
                    steps = [{"title": "Prepare a message draft",
                              "instructions": "Prepare the requested message for the user to review and send.",
                              "status": "pending", "result": "", "requires_user": True}]
                    self._store("save_progress", job_id, steps, job.get("result", ""))
                else:
                    steps = self._plan(job)

            partials = []
            for step in steps:
                self._store("assert_running", job_id)
                if step.get("status") == "done":
                    if step.get("result"):
                        partials.append(f"{step['title']}: {step['result']}")
                    continue
                step["status"] = "running"
                self._store("save_progress", job_id, steps, "\n\n".join(partials) or job.get("result", ""))
                if step.get("requires_user"):
                    prompt = (f"Original request: {job['request']}\n"
                              f"Prepare this draft: {step['instructions']}\n"
                              "Return only the draft. Do not send it.")
                    system = DRAFT_SYSTEM
                else:
                    prompt = (f"Original request: {job['request']}\n\n"
                              f"Current step: {step['title']}\n{step['instructions']}\n\n"
                              "Complete this step using only your knowledge. State uncertainty clearly.")
                    system = STEP_SYSTEM
                # The live path chooses the appropriate safe system instruction
                # from the marker; fakes simply receive the complete prompt.
                if system == DRAFT_SYSTEM:
                    prompt = "[DRAFT ONLY]\n" + prompt
                result = self._call_model(job, prompt)
                step["status"] = "done"
                step["result"] = result
                partials.append(f"{step['title']}: {result}")
                self._store("save_progress", job_id, steps, "\n\n".join(partials))

            final_job = self._store("assert_running", job_id)
            result = final_job.get("result", "")
            if any(step.get("requires_user") for step in steps):
                needs_message = "Draft saved. Review it and send it yourself when ready."
                self._store("finish", job_id, "needs_you", result, needs_message)
                self._notify(initial_job, needs_message, "info")
                return "needs_you"
            self._store("finish", job_id, "done", result)
            self._save_completed_research(initial_job, result)
            self._notify(initial_job, "Your project is complete.", "info")
            return "done"
        finally:
            stop_heartbeat.set()
            heartbeat_thread.join(timeout=1)

    def _handle_failure(self, job, error):
        message = f"{type(error).__name__}: {error}"[:2000]
        current = self._store("get_job", job["id"])
        if not current or current["status"] == "cancelled":
            return "cancelled"
        if isinstance(error, jobs.JobRequestLimit):
            reason = str(error) + " Start a new job with a narrower request to continue."
            self._store("finish", job["id"], "failed", current.get("result", ""), reason)
            self._notify(job, reason, "error")
            return "failed"
        attempts = current.get("attempts", 1)
        if attempts <= len(self.retry_delays):
            delay = self.retry_delays[attempts - 1]
            self._store("schedule_retry", job["id"], message, delay)
            log.warning("Job %s failed on attempt %d; retry in %ss: %s",
                        job["id"], attempts, delay, message)
            return "retry"
        reason = f"This project failed after {attempts} attempts: {message}"
        self._store("finish", job["id"], "failed", current.get("result", ""), reason)
        self._notify(job, reason, "error")
        return "failed"

    def run_once(self):
        job = self._store("claim_next")
        if job is None:
            return "idle"
        try:
            return self._run_claimed(job)
        except jobs.JobCancelled:
            return "cancelled"
        except Exception as error:
            return self._handle_failure(job, error)

    def startup(self):
        jobs.init_db(path=self.db_path)
        recovered = self._store("recover_running")
        if recovered:
            log.info("Requeued %d job(s) left running by a previous worker", recovered)
        return recovered

    def run_forever(self):
        self.startup()
        while not self._stopping.is_set():
            try:
                stalled = self._store("requeue_stalled", STALL_SECONDS)
                if stalled:
                    log.warning("Requeued %d stalled job(s)", stalled)
                outcome = self.run_once()
            except Exception:
                log.exception("Worker poll failed")
                outcome = "idle"
            if outcome == "idle":
                self._stopping.wait(self.poll_seconds)

    def stop(self):
        self._stopping.set()


def main():
    worker = Worker()
    try:
        worker.run_forever()
    except KeyboardInterrupt:
        worker.stop()


if __name__ == "__main__":
    main()
