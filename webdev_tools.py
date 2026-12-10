"""Rose's Web Development Agent.

Rose controls this agent to build and revise complete websites, component
libraries, design systems, sitemaps and UI patterns.  It keeps its own API key
(WEBDEV_API_KEY) and saves every project as real files that the Web Studio can
preview.

Security model:
- every project lives in one sites directory, confined by strict slug checks
- previews are served with a sandbox CSP, so generated code cannot call Rose's
  local API, read Rose's origin, or reach the network
- generation is rate limited, size capped, and logged as counts only
"""

import io
import json
import mimetypes
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from collections import deque
from datetime import datetime, timezone
from html import escape

HERE = os.path.dirname(os.path.abspath(__file__))
REGISTRY = os.path.join(HERE, "websites.json")
SITES_DIR = os.path.expanduser(os.getenv("ROSE_SITES_DIR", "~/Rose Sites"))
PREVIEW_ORIGIN = ""  # set by app.py when the isolated preview server is listening

MAX_SITES = 50
MAX_GENERATIONS_PER_HOUR = 10
MAX_DESCRIPTION_CHARS = 1500
MAX_PAGES_PER_SITE = 20
MAX_SITEMAP_URLS = 100
MAX_FILE_BYTES = 400_000
MAX_TOTAL_BYTES = 1_200_000
MAX_REVISION_BYTES = 80_000
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")

FENCE_RE = re.compile(r"```[ \t]*([A-Za-z0-9_+-]*)[ \t]*\r?\n?(.*?)```", re.S)

note = lambda _message: None  # app.py replaces this so actions show on the dashboard

_lock = threading.RLock()
_generation_times = deque()
_CLIENT = None
_CLIENT_KEY = ""


class WebDevError(Exception):
    """Base error with the HTTP status the web routes should use."""

    status = 503


class WebDevInputError(WebDevError):
    status = 400


class WebDevNotFoundError(WebDevError):
    status = 404


class WebDevRateLimitError(WebDevError):
    status = 429


class WebDevConfigError(WebDevError):
    status = 503


# --------------------------------------------------------------------- helpers
def _now():
    return datetime.now(timezone.utc)


def _iso(moment=None):
    return (moment or _now()).isoformat(timespec="seconds")


def model_name():
    return (os.getenv("ROSE_WEBDEV_MODEL", "").strip()
            or os.getenv("ROSE_MODEL", "").strip()
            or "gemini-3.5-flash-lite")


def key_mode():
    """Where the agent's model key comes from: dedicated, shared or missing."""
    if os.getenv("WEBDEV_API_KEY", "").strip():
        return "dedicated"
    if (os.getenv("ROSE_WEBDEV_USE_MAIN_KEY", "").strip() == "1"
            and os.getenv("GEMINI_API_KEY", "").strip()):
        return "shared"
    return "missing"


def status():
    with _lock:
        count = len(_load()["sites"])
    return {
        "configured": key_mode() != "missing",
        "key_mode": key_mode(),
        "model": model_name(),
        "sites": count,
        "limit_per_hour": MAX_GENERATIONS_PER_HOUR,
        "directory": SITES_DIR,
        "preview_origin": PREVIEW_ORIGIN,
    }


def _client():
    global _CLIENT, _CLIENT_KEY
    mode = key_mode()
    if mode == "missing":
        raise WebDevConfigError(
            "The web development agent needs its own key. Add WEBDEV_API_KEY to .env "
            "and restart Rose.")
    key = (os.getenv("WEBDEV_API_KEY", "").strip()
           or os.getenv("GEMINI_API_KEY", "").strip())
    if _CLIENT is None or _CLIENT_KEY != key:
        from google import genai
        _CLIENT = genai.Client(api_key=key)
        _CLIENT_KEY = key
    return _CLIENT


def _friendly_model_error(exc):
    text = str(exc)
    low = text.lower()
    if "429" in text or "quota" in low or "resource exhausted" in low:
        return "The web agent hit its API quota. Try again in a little while."
    if "404" in text or "not found" in low:
        return (f"The web agent's model ({model_name()}) is unavailable. "
                "Set ROSE_WEBDEV_MODEL in .env to a model this key can use.")
    if "401" in text or "403" in text or "api key" in low or "permission" in low:
        return "The web agent's API key was rejected. Check WEBDEV_API_KEY in .env."
    return "The web agent could not reach its model. Check the key and try again."


def _model_text(prompt, generator=None, json_mode=False, max_tokens=16384):
    if generator is not None:
        return generator(prompt)
    try:
        from google.genai import types
    except ImportError as exc:
        raise WebDevConfigError("The web agent needs the google-genai package.") from exc
    client = _client()
    config = types.GenerateContentConfig(
        max_output_tokens=max_tokens,
        temperature=0.65,
        response_mime_type="application/json" if json_mode else "text/plain",
    )
    last = None
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=model_name(), contents=prompt, config=config)
            text = (getattr(response, "text", None) or "").strip()
            if text:
                return text
            last = RuntimeError("The model returned an empty response.")
        except Exception as exc:  # noqa: BLE001 - translated below
            last = exc
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
    raise WebDevError(_friendly_model_error(last)) from last


def _reserve_generation(now=None):
    now = time.time() if now is None else float(now)
    with _lock:
        cutoff = now - 3600
        while _generation_times and _generation_times[0] < cutoff:
            _generation_times.popleft()
        if len(_generation_times) >= MAX_GENERATIONS_PER_HOUR:
            raise WebDevRateLimitError(
                f"The web agent builds at most {MAX_GENERATIONS_PER_HOUR} projects an hour. "
                "Give it a few minutes.")
        _generation_times.append(now)


def _clean_description(description):
    if not isinstance(description, str):
        raise WebDevInputError("Describe what you want me to build.")
    text = " ".join(description.split())
    if not text:
        raise WebDevInputError("Describe what you want me to build.")
    if len(text) > MAX_DESCRIPTION_CHARS:
        raise WebDevInputError(
            f"Keep web briefs under {MAX_DESCRIPTION_CHARS} characters.")
    return text


def _slugify(value):
    value = (value or "").lower()
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return (value[:40].rstrip("-") or "site")


def _unique_slug(base, sites):
    slug = base
    index = 2
    used = {site.get("slug") for site in sites}
    while slug in used:
        slug = f"{base}-{index}"[:60].rstrip("-")
        index += 1
    return slug


def _load():
    with _lock:
        try:
            with open(REGISTRY, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        sites = data.get("sites") if isinstance(data, dict) else None
        if not isinstance(sites, list):
            sites = []
        return {"sites": [site for site in sites if isinstance(site, dict)]}


def _save(data):
    with _lock:
        folder = os.path.dirname(REGISTRY)
        if folder:
            os.makedirs(folder, exist_ok=True)
        temp = REGISTRY + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(temp, REGISTRY)


def _fenced_blocks(text):
    return [match.group(2).strip() for match in FENCE_RE.finditer(text or "")]


def _strip_fences(text):
    text = FENCE_RE.sub(lambda match: match.group(2), text or "")
    lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
    return "\n".join(lines).strip()


def split_blocks(text, count):
    """Return `count` code blocks from model output, tolerating fences or --- lines."""
    blocks = _fenced_blocks(text)
    if len(blocks) >= count:
        return blocks[:count]
    parts = [part.strip() for part in re.split(r"(?m)^[ \t]*---+[ \t]*$", _strip_fences(text))]
    parts = [part for part in parts if part]
    if len(parts) >= count:
        return parts[:count]
    if count == 3 and len(blocks) == 2:
        return blocks + [""]
    if count == 2 and len(blocks) == 1 and "{" in blocks[0]:
        return blocks
    raise WebDevInputError(
        "The web agent returned an unexpected format. Try the request again.")


def _parse_json_object(text):
    blocks = _fenced_blocks(text)
    candidate = (blocks[0] if blocks else text or "").strip()
    try:
        value = json.loads(candidate)
    except ValueError:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start < 0 or end <= start:
            raise WebDevInputError("The web agent returned an unreadable sitemap.")
        try:
            value = json.loads(candidate[start:end + 1])
        except ValueError as exc:
            raise WebDevInputError("The web agent returned an unreadable sitemap.") from exc
    if not isinstance(value, dict):
        raise WebDevInputError("The web agent returned an unreadable sitemap.")
    return value


def _check_size(label, content):
    size = len(content.encode("utf-8"))
    if size > MAX_FILE_BYTES:
        raise WebDevInputError(
            f"The generated {label} is too large ({size // 1024} KB). "
            "Ask for a smaller build.")
    return size


def _validate_website(html, css):
    low = html.lower()
    if "<!doctype" not in low and "<html" not in low:
        raise WebDevInputError("The web agent did not return a complete HTML page.")
    if "</html>" not in low:
        raise WebDevInputError("The web agent returned an incomplete HTML page.")
    if "{" not in css or len(css.strip()) < 40:
        raise WebDevInputError("The web agent did not return a usable stylesheet.")


def _html_title(html, fallback):
    match = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    if match:
        title = " ".join(re.sub(r"<[^>]+>", "", match.group(1)).split())
        if title:
            return title[:80]
    return fallback


# --------------------------------------------------------------------- prompts
BASE_RULES = """You are Rose's web development agent. You write production-ready front-end
code: semantic HTML5, vanilla CSS and vanilla JavaScript. Never use Tailwind, React,
Vue, Bootstrap or any framework or component library.

Universal rules:
- Accessible by default: lang="en", focus-visible styles, labels, and text contrast
  of at least 4.5:1.
- Mobile-first responsive layouts with CSS grid and flexbox.
- Colours, type and spacing come from CSS custom properties in :root.
- No external assets except one optional Google Font <link>.
- No explanations, no preamble, no closing notes. Code blocks only.
"""


def _website_prompt(description, existing=None, plan=None):
    plan_text = ""
    if plan:
        plan_text = ("\n\nFollow this information architecture:\n"
                     + json.dumps(plan, ensure_ascii=False, indent=2))
    existing_text = ""
    if existing:
        existing_text = ("\n\nHere is the current site. Return the full updated files, "
                         "keeping what still works:\n" + existing[:MAX_REVISION_BYTES])
    return f"""{BASE_RULES}
Build a complete multi-page website.

Return exactly three fenced code blocks in this order:

```html
<!doctype html> ... complete document ... </html>
```

```css
/* complete stylesheet */
```

```js
// optional; leave empty if not needed
```

Requirements:
1. File names are fixed: the HTML links `styles.css` and `app.js`.
2. Multi-page behaviour uses a hash router (#home, #about, #contact). Every navigation
   link works, the active page is visible, and an unknown hash falls back to home.
3. Define in :root: --bg, --bg-subtle, --fg, --muted, --accent, --accent-subtle,
   --card, --border, --radius, --space-0 ... --space-6, --font-base, --font-heading.
4. Provide a light/dark toggle with a button that sets data-theme="dark" on <html>
   and remembers the choice in localStorage.
5. Include a skip link, a compact header nav, a real <main>, and a footer.
6. The page must look finished at 360px wide and at 1440px wide.
7. No placeholder lorem ipsum. Write real copy that fits the brief.
8. Keep total output under 60 KB.{plan_text}{existing_text}

Brief: {description}"""


def _component_prompt(description, existing=None):
    existing_text = ""
    if existing:
        existing_text = "\n\nCurrent component (return the full updated version):\n" + existing[:MAX_REVISION_BYTES]
    return f"""{BASE_RULES}
Build one reusable, self-contained web component.

Return exactly two fenced code blocks:

```html
<!-- documented markup for one component -->
```

```css
/* component styles, scoped to the component */
```

Requirements:
1. Use a custom element name with a hyphen, for example <profile-card>.
2. Document attributes and slots in an HTML comment above the markup.
3. Use :host {{ display:block }} and CSS custom properties with sensible fallbacks,
   e.g. color: var(--fg, #e8eef5).
4. Include a short inline <script type="module"> only if the component needs behaviour;
   keep it under 60 lines.
5. Responsive, keyboard accessible, and contrast-safe.{existing_text}

Brief: {description}"""


def _design_system_prompt(description, existing=None):
    existing_text = ""
    if existing:
        existing_text = "\n\nCurrent tokens (return the full updated version):\n" + existing[:MAX_REVISION_BYTES]
    return f"""{BASE_RULES}
Build a design system.

Return exactly two fenced code blocks:

```css
/* tokens: colours, radii, shadows, states */
```

```css
/* typography and spacing */
```

Requirements:
1. Block 1 defines :root colour tokens for light mode and a
   [data-theme="dark"] override. Required names: --bg, --bg-subtle, --fg, --muted,
   --accent, --accent-soft, --card, --border, --success, --error, --radius,
   --shadow.
2. Block 2 defines --font-base, --font-heading, --text-xs through --text-2xl,
   and --space-0 through --space-8 on an 8px scale, plus a .type-scale utility
   class set and a .stack utility class.
3. Every colour pair used for body text must reach 4.5:1 contrast.
4. Sensible fallbacks so the tokens work even if one variable is missing.{existing_text}

Brief: {description}"""


def _sitemap_prompt(description, existing=None):
    existing_text = ""
    if existing:
        existing_text = "\n\nCurrent sitemap (return the full updated version):\n" + existing[:MAX_REVISION_BYTES]
    return f"""You are Rose's web development agent. Design a sitemap and information
architecture. Return ONE JSON object only, with no markdown and no extra text.

Schema:
{{
  "pages": [{{"route": "/", "title": "Home", "sections": ["hero", "features"],
             "parent": null}}],
  "navigation": [{{"path": "/", "label": "Home"}}],
  "notes": "one or two sentences"
}}

Rules: max 20 pages; every route starts with /; include parent routes where it makes
sense; sections are short lowercase names; navigation lists the top-level pages only.
{existing_text}

Brief: {description}"""


def _pattern_prompt(description, existing=None):
    existing_text = ""
    if existing:
        existing_text = "\n\nCurrent pattern (return the full updated version):\n" + existing[:MAX_REVISION_BYTES]
    return f"""{BASE_RULES}
Build one polished UI pattern (accordion, tabs, modal, drawer, toast, dropdown,
pricing table, testimonial carousel, card grid, form layout, hero or CTA).

Return exactly two fenced code blocks:

```html
<!-- pattern markup, plus a small inline script if behaviour is required -->
```

```css
/* pattern styles */
```

Requirements:
1. Semantic, keyboard accessible, focus-visible, aria attributes where needed.
2. No global resets; scope every selector to a .pattern wrapper.
3. Use CSS custom properties with fallbacks for all colours and spacing.
4. Responsive from 320px up; no fixed pixel widths.
5. Realistic sample content, no lorem ipsum.{existing_text}

Brief: {description}"""


# --------------------------------------------------------------------- discovery
def _find_site(slug):
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        return None
    for site in _load()["sites"]:
        if site.get("slug") == slug:
            return site
    return None


def find_site(slug):
    return _find_site(slug)


def _match_site(name):
    text = " ".join(str(name or "").lower().split())
    if not text:
        raise WebDevInputError("Name the project you want me to change.")
    sites = _load()["sites"]
    for site in sites:
        if site.get("slug") == text:
            return site
    for site in sites:
        if text in str(site.get("title", "")).lower():
            return site
    raise WebDevNotFoundError("I couldn't find a project with that name.")


def _site_folder(slug):
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise WebDevNotFoundError("I couldn't find that project.")
    root = os.path.realpath(os.path.expanduser(SITES_DIR))
    folder = os.path.realpath(os.path.join(root, slug))
    if folder != root and not folder.startswith(root + os.sep):
        raise WebDevNotFoundError("I couldn't find that project.")
    return folder


def _read_files(record):
    folder = _site_folder(record["slug"])
    files = {}
    total = 0
    for entry in record.get("files", []):
        name = entry.get("name") if isinstance(entry, dict) else ""
        if not isinstance(name, str) or not FILE_RE.match(name):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as handle:
                content = handle.read()
        except OSError:
            continue
        total += len(content)
        if total > MAX_REVISION_BYTES:
            break
        files[name] = content
    return files


def _write_files(slug, files):
    folder = _site_folder(slug)
    os.makedirs(folder, exist_ok=True)
    total = 0
    for name, content in files.items():
        if not FILE_RE.match(name):
            raise WebDevInputError("The agent tried to write an unsafe file name.")
        total += _check_size(name, content)
        if total > MAX_TOTAL_BYTES:
            raise WebDevInputError("The generated project is too large. Ask for a smaller build.")
        temp = os.path.join(folder, name + ".tmp")
        with open(temp, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temp, os.path.join(folder, name))
    return total


def _remove_stale_files(slug, keep):
    folder = _site_folder(slug)
    if not os.path.isdir(folder):
        return
    for name in os.listdir(folder):
        if name == "site.json" or name in keep or name.endswith(".tmp"):
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            try:
                os.unlink(path)
            except OSError:
                pass


def _file_index(folder):
    entries = []
    for name in sorted(os.listdir(folder)):
        if name == "site.json" or name.endswith(".tmp"):
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            entries.append({"name": name, "size": os.path.getsize(path)})
    return entries


def _save_record(slug, kind, title, description, folder, entry, plan=None):
    files = _file_index(folder)
    record = {
        "id": uuid.uuid4().hex[:8],
        "slug": slug,
        "kind": kind,
        "title": (title or slug)[:80],
        "description": description,
        "created": _iso(),
        "updated": _iso(),
        "model": model_name(),
        "entry": entry,
        "preview": f"/webdev/site/{slug}/",
        "files": files,
        "bytes": sum(item["size"] for item in files),
    }
    if plan:
        record["plan"] = plan
    with open(os.path.join(folder, "site.json"), "w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=2)
    with _lock:
        data = _load()
        if len(data["sites"]) >= MAX_SITES:
            raise WebDevRateLimitError(
                f"The Web Studio holds {MAX_SITES} projects. Delete one before building more.")
        data["sites"].append(record)
        _save(data)
    note(f"Built {kind.replace('-', ' ')}: {record['title']} ({len(files)} files)")
    return record


def preview_url(slug):
    """Absolute preview URL when the isolated preview server is running."""
    if PREVIEW_ORIGIN:
        return f"{PREVIEW_ORIGIN}/{slug}/"
    return f"/webdev/site/{slug}/"


def public_record(record):
    if not record:
        return None
    shown = {
        key: record.get(key)
        for key in ("id", "slug", "kind", "title", "description", "created",
                    "updated", "model", "entry", "preview", "files", "bytes", "plan")
        if key in record
    }
    shown["preview"] = preview_url(record["slug"])
    return shown


def list_site_records():
    sites = sorted(_load()["sites"], key=lambda item: item.get("updated", ""), reverse=True)
    return [public_record(site) for site in sites]


def list_websites() -> str:
    """List the websites and design projects the owner has generated in the Web Studio. Use when they ask what sites exist or what needs revising."""
    sites = list_site_records()
    if not sites:
        return "The Web Studio is empty. Ask me to build a site whenever you like."
    lines = [f"{len(sites)} project(s) in the Web Studio:"]
    for site in sites[:20]:
        lines.append(f"- {site['title']} ({site['kind']}, /{site['slug']}/): "
                     f"{site.get('description', '')[:90]}")
    return "\n".join(lines)


# --------------------------------------------------------------------- preview wrappers
def _base_preview(title, body, head_extra=""):
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>{escape(title)}</title>
<style>
  body{{margin:0;padding:32px;background:#0b0f14;color:#e8eef5;
    font:16px/1.6 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}}
  h1{{font-size:1.5rem;margin:0 0 .5rem}}p{{color:#9fb0c2;margin:.4rem 0 1.5rem}}
  .label{{font-size:.7rem;letter-spacing:.14em;text-transform:uppercase;color:#7d92a6}}
  .wrap{{max-width:900px;margin:0 auto}}
  .swatch{{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:12px;margin:16px 0}}
  .swatch div{{border-radius:10px;padding:14px;border:1px solid #2a3b4d;min-height:74px;
    display:flex;align-items:flex-end;font-size:.75rem}}
  .row{{display:flex;align-items:center;gap:14px;padding:10px 0;border-bottom:1px solid #1e2a36}}
  .sp{{background:#14202c;height:14px;border-radius:3px}}
</style>
{head_extra}
</head>
<body><div class="wrap">{body}</div></body>
</html>"""


def _component_preview(title, markup, css):
    tag = re.search(r"<\s*([a-z][a-z0-9]*-[a-z0-9-]+)", markup or "", re.I)
    scoped = re.sub(r":host\b", tag.group(1), css) if tag else css
    head = f"""<style>:root{{--bg:#0b0f14;--fg:#e8eef5;--muted:#9fb0c2;--accent:#6fb3ff;
--accent-soft:#1b2c3f;--card:#111a24;--border:#2a3b4d;--radius:12px;
--space-1:.25rem;--space-2:.5rem;--space-3:.75rem;--space-4:1rem;--space-5:1.5rem;
--space-6:2rem;--font-base:ui-sans-serif,system-ui;--font-heading:inherit}}
{scoped}</style>"""
    body = f"<p class='label'>Component preview</p><h1>{escape(title)}</h1>{markup}"
    return _base_preview(title, body, head)


def _design_system_preview(title, tokens, typography):
    colours = ["--bg", "--bg-subtle", "--fg", "--muted", "--accent",
               "--accent-soft", "--card", "--border", "--success", "--error"]
    swatches = "".join(
        f"<div style='background:var({name},#24303c);color:var(--fg,#fff)'>{name}</div>"
        for name in colours)
    sizes = ["--text-xs", "--text-sm", "--text-base", "--text-lg", "--text-xl", "--text-2xl"]
    rows = "".join(
        f"<div class='row'><span class='label' style='width:90px'>{name}</span>"
        f"<span style='font-size:var({name},1rem)'>The quick brown fox</span></div>"
        for name in sizes)
    spacers = "".join(
        f"<div class='row'><span class='label' style='width:90px'>--space-{i}</span>"
        f"<div class='sp' style='width:var(--space-{i},{i*4}px)'></div></div>"
        for i in range(0, 9))
    body = (f"<p class='label'>Design system preview</p><h1>{escape(title)}</h1>"
            f"<h2 style='font-size:1.1rem'>Colour tokens</h2><div class='swatch'>{swatches}</div>"
            f"<h2 style='font-size:1.1rem'>Type scale</h2>{rows}"
            f"<h2 style='font-size:1.1rem'>Spacing</h2>{spacers}")
    head = ('<link rel="stylesheet" href="tokens.css">'
            '<link rel="stylesheet" href="typography.css">')
    return _base_preview(title, body, head)


def _sitemap_preview(title, sitemap):
    pages = sitemap.get("pages") or []
    nav = sitemap.get("navigation") or []
    rows = "".join(
        f"<div class='row'><span class='label' style='width:190px'>{escape(str(page.get('route', '/')))}</span>"
        f"<strong>{escape(str(page.get('title', '')))}</strong>"
        f"<span style='color:#9fb0c2;font-size:.85rem'>"
        f"{escape(', '.join(str(s) for s in (page.get('sections') or [])))}</span></div>"
        for page in pages if isinstance(page, dict))
    navline = " · ".join(
        f"{escape(str(item.get('label', '')))} ({escape(str(item.get('path', '')))})"
        for item in nav if isinstance(item, dict))
    body = (f"<p class='label'>Information architecture</p><h1>{escape(title)}</h1>"
            f"<p>{navline}</p>{rows}"
            f"<p class='label'>Raw sitemap</p><pre style='white-space:pre-wrap;color:#9fb0c2'>"
            f"{escape(json.dumps(sitemap, indent=2))}</pre>")
    return _base_preview(title, body)


def _pattern_preview(title, markup, css):
    head = ('<style>:root{--bg:#0b0f14;--fg:#e8eef5;--muted:#9fb0c2;--accent:#6fb3ff;'
            '--accent-soft:#1b2c3f;--card:#111a24;--border:#2a3b4d;--radius:12px;'
            '--space-1:.25rem;--space-2:.5rem;--space-3:.75rem;--space-4:1rem;'
            '--space-5:1.5rem;--space-6:2rem}'
            + css + '</style>')
    body = f"<p class='label'>UI pattern preview</p><h1>{escape(title)}</h1>{markup}"
    return _base_preview(title, body, head)


# --------------------------------------------------------------------- builders
def _build_website(description, name="", generator=None, now=None):
    description = _clean_description(description)
    with _lock:
        sites = _load()["sites"]
    if len(sites) >= MAX_SITES:
        raise WebDevRateLimitError(
            f"The Web Studio holds {MAX_SITES} projects. Delete one before building more.")
    _reserve_generation(now)

    plan = None
    if (os.getenv("ROSE_WEBDEV_PLAN", "1").strip() != "0"
            and os.getenv("ROSE_WEBDEV_SKIP_PLAN", "0") != "1"):
        try:
            plan = _build_sitemap_data(description, generator=generator)
        except Exception:  # planning is optional; never block the build
            plan = None

    prompt = _website_prompt(description, plan=plan)
    text = _model_text(prompt, generator=generator, max_tokens=16384)
    html, css, js = split_blocks(text, 3)
    _validate_website(html, css)

    slug = _unique_slug(_slugify(name or description[:40]), sites)
    files = {"index.html": html, "styles.css": css}
    if js.strip():
        files["app.js"] = js
    elif re.search(r"app\.js", html):
        files["app.js"] = "// no behaviour required\n"
    folder = _site_folder(slug)
    _write_files(slug, files)
    _remove_stale_files(slug, set(files))
    title = name.strip()[:80] or _html_title(html, description[:60])
    return _save_record(slug, "website", title, description, folder, "index.html", plan)


def _build_components(description, name="", generator=None, now=None):
    description = _clean_description(description)
    with _lock:
        sites = _load()["sites"]
    _reserve_generation(now)
    text = _model_text(_component_prompt(description), generator=generator, max_tokens=12288)
    markup, css = split_blocks(text, 2)
    if "<" not in markup or "{" not in css:
        raise WebDevInputError("The web agent did not return a usable component.")
    slug = _unique_slug(_slugify(name or description[:40]), sites)
    files = {
        "component.html": markup,
        "component.css": css,
        "preview.html": _component_preview(
            name or description[:60], markup, css),
    }
    folder = _site_folder(slug)
    _write_files(slug, files)
    _remove_stale_files(slug, set(files))
    return _save_record(slug, "components", name.strip()[:80] or description[:60],
                        description, folder, "preview.html")


def _build_design_system(description, name="", generator=None, now=None):
    description = _clean_description(description)
    with _lock:
        sites = _load()["sites"]
    _reserve_generation(now)
    text = _model_text(_design_system_prompt(description), generator=generator,
                       max_tokens=10240)
    tokens, typography = split_blocks(text, 2)
    if "{" not in tokens or "{" not in typography:
        raise WebDevInputError("The web agent did not return usable design tokens.")
    slug = _unique_slug(_slugify(name or description[:40]), sites)
    files = {
        "tokens.css": tokens,
        "typography.css": typography,
        "preview.html": _design_system_preview(
            name or description[:60], tokens, typography),
    }
    folder = _site_folder(slug)
    _write_files(slug, files)
    _remove_stale_files(slug, set(files))
    return _save_record(slug, "design-system", name.strip()[:80] or description[:60],
                        description, folder, "preview.html")


def _build_sitemap_data(description, generator=None):
    text = _model_text(_sitemap_prompt(description), generator=generator,
                       json_mode=True, max_tokens=4096)
    data = _parse_json_object(text)
    pages = data.get("pages")
    if not isinstance(pages, list) or not pages:
        raise WebDevInputError("The web agent did not return any pages.")
    clean_pages = []
    for page in pages[:MAX_PAGES_PER_SITE]:
        if not isinstance(page, dict):
            continue
        route = str(page.get("route", "/")).strip() or "/"
        if not route.startswith("/"):
            route = "/" + route
        clean_pages.append({
            "route": route[:120],
            "title": str(page.get("title", route))[:80],
            "sections": [str(s)[:40] for s in (page.get("sections") or [])
                         if isinstance(s, (str, int))][:20],
            "parent": page.get("parent") if isinstance(page.get("parent"), str) else None,
        })
    if not clean_pages:
        raise WebDevInputError("The web agent did not return readable pages.")
    navigation = []
    for item in (data.get("navigation") or [])[:20]:
        if isinstance(item, dict) and item.get("path") and item.get("label"):
            navigation.append({"path": str(item["path"])[:120],
                               "label": str(item["label"])[:60]})
    return {
        "pages": clean_pages,
        "navigation": navigation or [{"path": p["route"], "label": p["title"]}
                                     for p in clean_pages[:6]],
        "notes": str(data.get("notes", ""))[:400],
    }


def _build_sitemap(description, name="", generator=None, now=None):
    description = _clean_description(description)
    with _lock:
        sites = _load()["sites"]
    _reserve_generation(now)
    sitemap = _build_sitemap_data(description, generator=generator)
    slug = _unique_slug(_slugify(name or description[:40]), sites)
    title = name.strip()[:80] or sitemap["pages"][0].get("title") or description[:60]
    files = {
        "sitemap.json": json.dumps(sitemap, ensure_ascii=False, indent=2),
        "preview.html": _sitemap_preview(title, sitemap),
    }
    folder = _site_folder(slug)
    _write_files(slug, files)
    _remove_stale_files(slug, set(files))
    return _save_record(slug, "sitemap", title, description, folder, "preview.html",
                        plan=sitemap)


def _build_pattern(description, name="", generator=None, now=None):
    description = _clean_description(description)
    with _lock:
        sites = _load()["sites"]
    _reserve_generation(now)
    text = _model_text(_pattern_prompt(description), generator=generator, max_tokens=12288)
    markup, css = split_blocks(text, 2)
    if "<" not in markup or "{" not in css:
        raise WebDevInputError("The web agent did not return a usable UI pattern.")
    slug = _unique_slug(_slugify(name or description[:40]), sites)
    files = {
        "pattern.html": markup,
        "pattern.css": css,
        "preview.html": _pattern_preview(name or description[:60], markup, css),
    }
    folder = _site_folder(slug)
    _write_files(slug, files)
    _remove_stale_files(slug, set(files))
    return _save_record(slug, "pattern", name.strip()[:80] or description[:60],
                        description, folder, "preview.html")


BUILDERS = {
    "website": _build_website,
    "components": _build_components,
    "design-system": _build_design_system,
    "sitemap": _build_sitemap,
    "pattern": _build_pattern,
}


def build(kind, description, name="", generator=None):
    """Route a build request to the right generator."""
    normal = str(kind or "website").strip().lower()
    normal = {"component": "components", "components": "components",
              "design_system": "design-system", "tokens": "design-system",
              "ui-pattern": "pattern", "ui_pattern": "pattern"}.get(normal, normal)
    builder = BUILDERS.get(normal)
    if builder is None:
        raise WebDevInputError("Choose website, components, design-system, sitemap or pattern.")
    record = builder(description, name=name, generator=generator)
    return record


def revise(slug, change, generator=None):
    """Regenerate an existing project with a change request."""
    change = _clean_description(change)
    record = _find_site(slug)
    if not record:
        raise WebDevNotFoundError("I couldn't find that project.")
    if record.get("kind") not in BUILDERS:
        raise WebDevInputError("That project cannot be revised.")
    _reserve_generation()
    files = _read_files(record)
    existing = "\n\n".join(f"--- {name} ---\n{text}" for name, text in files.items())
    brief = (f"{record.get('description', '')}\n\n"
             f"Revision request: {change}\n"
             "Return the complete updated files, not a diff or an explanation.")
    kind = record["kind"]
    if kind == "website":
        text = _model_text(_website_prompt(brief, existing=existing),
                           generator=generator, max_tokens=16384)
        html, css, js = split_blocks(text, 3)
        _validate_website(html, css)
        new_files = {"index.html": html, "styles.css": css}
        if js.strip():
            new_files["app.js"] = js
        elif re.search(r"app\.js", html):
            new_files["app.js"] = "// no behaviour required\n"
        entry = "index.html"
    elif kind == "components":
        text = _model_text(_component_prompt(brief, existing=existing),
                           generator=generator, max_tokens=12288)
        markup, css = split_blocks(text, 2)
        new_files = {"component.html": markup, "component.css": css,
                     "preview.html": _component_preview(record["title"], markup, css)}
        entry = "preview.html"
    elif kind == "design-system":
        text = _model_text(
            _design_system_prompt(brief, existing=existing),
            generator=generator, max_tokens=10240)
        tokens, typography = split_blocks(text, 2)
        new_files = {"tokens.css": tokens, "typography.css": typography,
                     "preview.html": _design_system_preview(
                         record["title"], tokens, typography)}
        entry = "preview.html"
    elif kind == "sitemap":
        sitemap = _build_sitemap_data(brief, generator=generator)
        new_files = {"sitemap.json": json.dumps(sitemap, ensure_ascii=False, indent=2),
                     "preview.html": _sitemap_preview(record["title"], sitemap)}
        record["plan"] = sitemap
        entry = "preview.html"
    else:
        text = _model_text(_pattern_prompt(brief, existing=existing),
                           generator=generator, max_tokens=12288)
        markup, css = split_blocks(text, 2)
        new_files = {"pattern.html": markup, "pattern.css": css,
                     "preview.html": _pattern_preview(record["title"], markup, css)}
        entry = "preview.html"

    folder = _site_folder(record["slug"])
    _write_files(record["slug"], new_files)
    _remove_stale_files(record["slug"], set(new_files))
    record["updated"] = _iso()
    record["entry"] = entry
    record["files"] = _file_index(folder)
    record["bytes"] = sum(item["size"] for item in record["files"])
    with _lock:
        data = _load()
        for index, site in enumerate(data["sites"]):
            if site.get("slug") == record["slug"]:
                data["sites"][index] = record
                break
        _save(data)
    with open(os.path.join(folder, "site.json"), "w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=2)
    note(f"Revised {record['kind']}: {record['title']}")
    return record


def delete_record(slug):
    record = _find_site(slug)
    if not record:
        raise WebDevNotFoundError("I couldn't find that project.")
    folder = _site_folder(slug)
    if os.path.isdir(folder):
        shutil.rmtree(folder)
    with _lock:
        data = _load()
        data["sites"] = [site for site in data["sites"]
                         if site.get("slug") != slug]
        _save(data)
    note(f"Deleted {record.get('kind', 'project')}: {record.get('title', slug)}")
    return True


def site_file_path(slug, filename):
    """Resolve a preview file, refusing anything outside the project folder."""
    record = _find_site(slug)
    if not record:
        return None
    folder = _site_folder(slug)
    if not os.path.isdir(folder):
        return None
    name = filename or record.get("entry") or "index.html"
    if name in {"", ".", ".."} or name.startswith(".") or ".." in name or "\\" in name:
        return None
    target = os.path.realpath(os.path.join(folder, name))
    if not target.startswith(folder + os.sep) or not os.path.isfile(target):
        return None
    if os.path.getsize(target) > 2_000_000:
        return None
    return target


def file_mimetype(path):
    return mimetypes.guess_type(path)[0] or "text/plain"


def site_zip_bytes(slug):
    record = _find_site(slug)
    if not record:
        raise WebDevNotFoundError("I couldn't find that project.")
    folder = _site_folder(slug)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(os.listdir(folder)):
            if name.endswith(".tmp"):
                continue
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                archive.write(path, arcname=name)
    buffer.seek(0)
    return buffer.read()


# --------------------------------------------------------------------- tools for Rose
def _refusal(error):
    message = str(error)
    note(f"Web agent: {message[:120]}")
    return message


def generate_website(description: str, name: str = "") -> str:
    """Build a complete multi-page website from a description. Use when the owner wants a website, landing page, portfolio, storefront or web app front-end. Returns a short summary the Web Studio shows."""
    try:
        record = _build_website(description, name=name)
    except WebDevError as error:
        return _refusal(error)
    return (f"Built the website '{record['title']}' ({len(record['files'])} files). "
            "It is in the Web Studio, ready to preview and revise.")


def revise_website(site: str, change: str) -> str:
    """Revise an existing Web Studio project. Pass the project name or slug and the change to make."""
    try:
        record = _match_site(site)
        record = revise(record["slug"], change)
    except WebDevError as error:
        return _refusal(error)
    return (f"Updated '{record['title']}' with that change. "
            "The new version is in the Web Studio.")


def generate_component_library(description: str, name: str = "") -> str:
    """Build a reusable UI component (custom element) with HTML and CSS from a description."""
    try:
        record = _build_components(description, name=name)
    except WebDevError as error:
        return _refusal(error)
    return (f"Built the component '{record['title']}'. "
            "It is in the Web Studio with a live preview.")


def generate_design_system(description: str, name: str = "") -> str:
    """Build a design system of colour, typography and spacing tokens plus a token preview."""
    try:
        record = _build_design_system(description, name=name)
    except WebDevError as error:
        return _refusal(error)
    return (f"Built the design system '{record['title']}'. "
            "Tokens and a swatch preview are in the Web Studio.")


def create_sitemap(description: str, name: str = "") -> str:
    """Create a sitemap and information architecture for a site, as JSON plus a visual preview."""
    try:
        record = _build_sitemap(description, name=name)
    except WebDevError as error:
        return _refusal(error)
    pages = len((record.get("plan") or {}).get("pages") or [])
    extra = f" It has {pages} pages." if pages else ""
    return (f"Created the sitemap '{record['title']}'.{extra} "
            "Open the Web Studio to see the page tree.")


def generate_ui_pattern(description: str, name: str = "") -> str:
    """Build one polished UI pattern such as an accordion, tabs, modal, drawer, toast, pricing table or hero."""
    try:
        record = _build_pattern(description, name=name)
    except WebDevError as error:
        return _refusal(error)
    return (f"Built the UI pattern '{record['title']}'. "
            "It is in the Web Studio with a live preview.")


def delete_website(site: str) -> str:
    """Delete a Web Studio project. Only use after the owner explicitly confirms which project to remove."""
    try:
        record = _match_site(site)
        title = record.get("title", record["slug"])
        delete_record(record["slug"])
    except WebDevError as error:
        return _refusal(error)
    return f"Deleted '{title}' from the Web Studio."


TOOLS = [
    generate_website,
    revise_website,
    generate_component_library,
    generate_design_system,
    create_sitemap,
    generate_ui_pattern,
    list_websites,
    delete_website,
]
