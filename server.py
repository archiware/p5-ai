#!/usr/bin/env python3
"""Archiware P5 MCP server: knowledge, configuration and operation of one P5 server via REST v2 and v1."""

import base64
import http.client
import json
import os
import re
from typing import Any
from urllib.parse import quote, unquote, urlencode
import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

__version__ = "1.0.5"

# Connection to the one P5 server this MCP server works with. Host, user and
# password must be set in the MCP client's configuration; the port defaults to
# the P5 standard port 8000. No other defaults: a missing value is reported as
# such instead of failing later as "wrong password" or "not reachable".
P5_HOST = os.environ.get("P5_HOST", "").strip()
P5_PORT = os.environ.get("P5_PORT", "").strip() or "8000"
P5_USER = os.environ.get("P5_USER", "").strip()
P5_PASSWORD = os.environ.get("P5_PASSWORD", "")
_MISSING = [n for n, v in (("P5_HOST", P5_HOST), ("P5_USER", P5_USER),
                           ("P5_PASSWORD", P5_PASSWORD)) if not v]

BASE_URL = f"http://{P5_HOST}:{P5_PORT}/rest/v1"
# Seconds to wait for P5. Searches in large archive indexes can take minutes.
TIMEOUT = float(os.environ.get("P5_TIMEOUT", "30"))
SEARCH_TIMEOUT = float(os.environ.get("P5_SEARCH_TIMEOUT", "600"))

SERVER_BASE = f"http://{P5_HOST}:{P5_PORT}"

INSTRUCTIONS = """\
You work with one Archiware P5 server through its REST API.

Before helping with P5, call get_p5_knowledge() (the overview). It is delivered
by this P5 server for its version and contains the rules for helping users:
how to find what to read, how to check the configuration, when to ask, and the
safety rules. Its rules take precedence over anything else you know about P5.

Always:
- Base every statement on this server's P5 version and say so when it matters
  ("On your P5 8.1 …"). Every knowledge answer starts with server, version and
  knowledge revision; if the version changes, read the knowledge again.
- Facts about the installation come only from the API, never from memory.
- This MCP server works with exactly one P5 server (see get_p5_server). If it
  is not reachable, say so with its address and ask whether P5 is running;
  never suggest other servers, addresses, tunnels or configuration changes
  from memory or from earlier conversations.
- Answer in the language the user writes in, from the first answer on and in
  every message, also short status messages (a user writing German gets German
  throughout, even for "Hallo").
- Talk to the user in P5's terms: name what P5 will create, change or delete as
  the P5 GUI and manual do (e.g. "a container pool for archiving, with its
  volume and drive in /data/archive"; "the originals are not deleted"). Do not
  use API words or field names (prepare, setup, effect, order, start link,
  endpoints, "through the API", internal field names such as postDelete or
  types such as archive.container) unless the user asks for them.
- P5 names of products, menus, pages, fields and buttons stay exactly as in the
  English P5 GUI, in every language (German: "Öffne **Host Sync Plan** und
  klicke auf **Start now**"); only the explanation is in the user's language.
- Before any change, tell the user what will be created or changed and wait
  for their yes. Where P5 offers a prepare step, call it first and tell the
  user in P5's terms what its 'effect' says will happen; call 'start' only
  after the user's explicit yes for exactly that change. Start or discard only
  what you prepared yourself. Do not tell the user that a prepared change
  expires; if it has expired when they answer, prepare it again (see
  start_p5_order).
- Whenever you name a place in the P5 GUI, give it as a clickable link from
  get_gui_link() (Markdown: [License Manager](<link>)), then name the button
  or field on that page (e.g. "→ Get Trial License"). For dialogs and wizard
  steps link the page that opens them. Give the menu path only in addition,
  never instead of the link. Links outside P5 (e.g. the Archiware portal) only
  if the knowledge gives the address; never make one up.
"""

# Call log for test sessions: with P5_CALL_LOG=<file> every tool call is appended
# as one JSON line (time, process, tool, arguments, result or error, duration).
# Off unless the variable is set; secrets in arguments are masked.
CALL_LOG = os.environ.get("P5_CALL_LOG", "")


def _log_call(entry: dict) -> None:
    if not CALL_LOG:
        return
    try:
        with open(CALL_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass  # logging must never break a tool call


_SECRET = re.compile(r"pass|secret|token|lickey|licensekey|accesskey|secretkey", re.I)


def _mask(value: Any) -> Any:
    """Mask secrets at any depth (e.g. data.lickey of a license)."""
    if isinstance(value, dict):
        return {k: ("***" if _SECRET.search(str(k)) else _mask(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(v) for v in value]
    return value


def _result_text(res: Any) -> str:
    blocks = res[0] if isinstance(res, tuple) else res
    if isinstance(blocks, dict):
        return json.dumps(blocks, ensure_ascii=False, default=str)
    return " ".join(getattr(b, "text", "") for b in (blocks or []))


# Knowledge first: tools that change something (annotations WRITE or
# DESTRUCTIVE) refuse until this process has read the overview. In two user
# sessions Claude skipped the overview despite the instructions and ran into
# avoidable errors; an error message it follows reliably.
_OVERVIEW_READ = False
_KNOWLEDGE_FIRST = ("Read get_p5_knowledge() (the overview) first: it has the rules and "
                    "the signpost for this P5 server, e.g. which manual sections and GUI "
                    "pages to read for this task. Then call this tool again.")


class _LoggingFastMCP(FastMCP):
    async def call_tool(self, name: str, arguments: dict[str, Any]):
        if _MISSING:
            raise P5Error(f"The MCP server is not configured: {', '.join(_MISSING)} "
                          "missing. P5_HOST, P5_USER and P5_PASSWORD (and P5_PORT if P5 "
                          "does not use port 8000) must be set in the MCP server "
                          "configuration of the chat app. Tell the user what is missing; "
                          "do not guess values.")
        if not _OVERVIEW_READ:
            tool = self._tool_manager.get_tool(name)
            ann = getattr(tool, "annotations", None) if tool else None
            if tool and not (ann and ann.readOnlyHint):
                if CALL_LOG:
                    import time
                    _log_call({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": os.getpid(),
                               "tool": name, "arguments": _mask(arguments), "ok": False,
                               "error": "refused: overview not read", "seconds": 0})
                raise P5Error(_KNOWLEDGE_FIRST)
        if not CALL_LOG:
            return await super().call_tool(name, arguments)
        import time
        t = time.time()
        stamp = lambda x: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(x)) + f".{int(x % 1 * 1000):03d}"
        entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "pid": os.getpid(),
                 "start": stamp(t), "tool": name, "arguments": _mask(arguments),
                 "argument_chars": len(json.dumps(arguments or {}, ensure_ascii=False))}
        try:
            res = await super().call_tool(name, arguments)
        except Exception as e:
            end = time.time()
            entry.update(ok=False, error=str(e)[:2000], result_chars=len(str(e)),
                         end=stamp(end), seconds=round(end - t, 3))
            _log_call(entry)
            raise
        text = re.sub(r'("(?:lickey|password|secretKey|accessKey)":\s*")[^"]*(")', r"\1***\2",
                      _result_text(res), flags=re.I)
        end = time.time()
        entry.update(ok=True, result=text[:2000], result_chars=len(text),
                     end=stamp(end), seconds=round(end - t, 3))
        _log_call(entry)
        return res


mcp = _LoggingFastMCP("archiware-p5", instructions=INSTRUCTIONS)
if CALL_LOG:
    _log_call({"time": __import__("time").strftime("%Y-%m-%d %H:%M:%S"), "pid": os.getpid(),
               "event": "start", "version": __version__, "p5": f"{P5_HOST}:{P5_PORT}"})
mcp._mcp_server.version = __version__  # FastMCP has no public version parameter

# Tool annotations let MCP clients (e.g. Claude Desktop) tell harmless reads
# from changes and from operations that delete, abort or overwrite.
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)


class P5Error(Exception):
    """Error with a message meant to be shown to the model/user as-is."""


def _http_error(status: int, method: str, path: str, body: str) -> P5Error:
    body = body.strip()
    if body in ("{}", "[]", '""'):
        body = ""
    if body.lower().startswith(("<!doctype", "<html")):  # NaviServer error page → plain text
        body = re.sub(r"<title>.*?</title>|<style.*?</style>", " ", body, flags=re.S | re.I)
        body = " ".join(re.sub(r"<[^>]+>", " ", body).split())
    if len(body) > 2000:
        body = body[:2000] + " …(truncated)"
    if status == 401:
        hint = "Authentication failed — check P5_USER / P5_PASSWORD."
    elif status == 403:
        hint = "Access denied — the P5 user lacks permission for this operation."
    elif status == 404:
        hint = "Not found — the resource ID or endpoint does not exist on this P5 server."
    else:
        hint = f"P5 returned HTTP {status}."
    msg = f"{hint} ({method} /rest/v1{path})"
    return P5Error(f"{msg}\nP5 response: {body}" if body else msg)


def _connect_error(exc: Exception) -> P5Error:
    return P5Error(f"The P5 server at {P5_HOST}:{P5_PORT} is not reachable ({exc}). "
                   "This MCP server works only with this P5 server. Tell the user it "
                   "is not reachable and ask whether P5 is running there; do not "
                   "suggest another server, a tunnel or a configuration change.")


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(
        base_url=BASE_URL,
        auth=(P5_USER, P5_PASSWORD),
        headers={"Accept": "application/json"},
        timeout=timeout,
    )


def _h(**kwargs) -> dict:
    # Headers for _req_raw_path only, ASCII values. v1 does not URL-decode
    # header values (except path at …/entries), so every other v1 parameter
    # goes as a query parameter (_b), which P5 copies into the headers.
    return {k: str(v) for k, v in kwargs.items() if v is not None}


def _seg(value: str) -> str:
    """One URL path segment. Entry IDs come from P5 URL-encoded
    (Default-Archive%23...) but are needed raw elsewhere (Default-Archive#...);
    accept both and encode exactly once ('#' would otherwise end the path)."""
    return quote(unquote(str(value)), safe="")


def _b(**kwargs) -> dict | None:
    d = {k: v for k, v in kwargs.items() if v is not None}
    return d if d else None


def _parse(body: str, content_type: str) -> Any:
    if "json" in content_type:
        try:
            return json.loads(body) if body.strip() else None
        except ValueError:
            pass
    return body


def _req(method: str, path: str, *, params=None, headers=None, json=None,
         timeout: float | None = None) -> Any:
    timeout = timeout or TIMEOUT
    try:
        with _client(timeout) as client:
            r = client.request(method, path, params=params, headers=headers, json=json)
    except httpx.TimeoutException as e:
        raise P5Error(f"P5 did not answer within {timeout:g}s ({method} /rest/v1{path}).") from e
    except httpx.TransportError as e:
        raise _connect_error(e) from e
    if r.status_code >= 400:
        raise _http_error(r.status_code, method, path, r.text)
    return _parse(r.text, r.headers.get("content-type", ""))


def _req_raw_path(path: str, extra_headers: dict | None = None) -> Any:
    """GET request using http.client to preserve double slashes httpx would normalize away."""
    auth = base64.b64encode(f"{P5_USER}:{P5_PASSWORD}".encode()).decode()
    hdrs = {"Authorization": f"Basic {auth}", "Accept": "application/json"}
    if extra_headers:
        hdrs.update({k: str(v) for k, v in extra_headers.items()})
    conn = http.client.HTTPConnection(P5_HOST, int(P5_PORT), timeout=TIMEOUT)
    try:
        try:
            conn.request("GET", f"/rest/v1{path}", headers=hdrs)
            r = conn.getresponse()
            body = r.read().decode("utf-8", errors="replace")
        except TimeoutError as e:
            raise P5Error(f"P5 did not answer within {TIMEOUT:g}s (GET /rest/v1{path}).") from e
        except OSError as e:
            raise _connect_error(e) from e
        if r.status >= 400:
            raise _http_error(r.status, "GET", path, body)
        return _parse(body, r.getheader("content-type", "application/json"))
    finally:
        conn.close()


# ── REST v2, version and knowledge ────────────────────────────────────────────

def _v2(method: str, path: str, *, json=None, headers=None,
        timeout: float | None = None) -> tuple[Any, httpx.Headers]:
    """Call /rest/v2<path>; returns (parsed body, response headers)."""
    timeout = timeout or TIMEOUT
    url = f"{SERVER_BASE}/rest/v2{path}"
    try:
        with httpx.Client(auth=(P5_USER, P5_PASSWORD), timeout=timeout,
                          headers={"Accept": "application/json, text/markdown"}) as c:
            r = c.request(method, url, json=json, headers=headers)
    except httpx.TimeoutException as e:
        raise P5Error(f"P5 did not answer within {timeout:g}s ({method} /rest/v2{path}).") from e
    except httpx.TransportError as e:
        raise _connect_error(e) from e
    if r.status_code >= 400:
        err = _http_error(r.status_code, method, path, r.text)
        raise P5Error(str(err).replace("/rest/v1", "/rest/v2", 1))
    return _parse(r.text, r.headers.get("content-type", "")), r.headers


def _version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


def _server_info() -> dict:
    """P5 identity, read fresh on every call (the server may be upgraded)."""
    info = _req("GET", "/general/srvinfo")
    version = info.get("lexxvers", "") if isinstance(info, dict) else ""
    try:
        _v2("GET", "")
        has_v2 = True
    except P5Error:
        has_v2 = False
    return {
        "server": f"{P5_HOST}:{P5_PORT}",
        "hostname": info.get("hostname") if isinstance(info, dict) else None,
        "version": version,
        "platform": info.get("platform") if isinstance(info, dict) else None,
        "restV2": has_v2,
        "gui": f"{SERVER_BASE}/lexxapp/",
        "deepLinks": has_v2 and _version_tuple(version) >= (8, 1),
    }


@mcp.tool(annotations=READ)
def get_p5_server() -> Any:
    """Identify the P5 server this MCP server talks to: address, P5 version,
    platform, whether REST v2 is available, the GUI address and whether the GUI
    supports direct links (get_gui_link). Call it when the version matters or
    to check that P5 is reachable."""
    info = {**_server_info(), "note": _SERVER_NOTE}
    warning = _license_warning()
    if warning:
        info["licenseWarning"] = warning
    return info


def _license_warning() -> str | None:
    """A warning for the user when P5 has no usable license: none entered, all
    disabled (expired), running on interim, or a trial ending within 14 days.
    None if all is well or the licenses cannot be read (e.g. user rights)."""
    import datetime
    try:
        body, _ = _v2("GET", "/config/license")
    except P5Error:
        return None
    items = body.get("items") or []
    trial = ("A free trial license is available in the License Manager: give the link "
             "get_gui_link('home', 'resource/License') and the button 'Get Trial License'.")
    if not items:
        return ("Warn the user: no license is entered on this P5 server, so no backup, "
                "archive or synchronization can run. " + trial)
    # the list has only name and status; expiry and interim are in each entry
    attrs = []
    for i in items:
        try:
            detail, _ = _v2("GET", f"/config/license/{_seg(str(i.get('name', '')))}")
            attrs.append({**i, **(detail.get("attributes") or {})})
        except P5Error:
            attrs.append(i)
    if all(a.get("status") == "Disabled" for a in attrs):
        return ("Warn the user: no license on this P5 server is enabled (expired or not "
                "valid for this host), so nothing licensed can run. Check the License "
                "Manager (link from get_gui_link('home', 'resource/License')). " + trial)
    notes = []
    for i, a in zip(items, attrs):
        name = a.get("productName") or a.get("product") or i.get("name")
        if a.get("interimExpires"):
            notes.append(f"license {name} does not match this host or its maintenance "
                         f"ended; P5 runs it only until {a['interimExpires']}")
        exp = a.get("exptime")
        if exp and a.get("status") == "Enabled":
            for fmt in ("%d-%b-%Y", "%Y-%m-%d"):
                try:
                    days = (datetime.datetime.strptime(exp, fmt).date()
                            - datetime.date.today()).days
                except ValueError:
                    continue
                if days <= 14:
                    notes.append(f"license {name} expires on {exp} ({max(days, 0)} days)")
                break
    if notes:
        return ("Tell the user: " + "; ".join(notes) + ". The License Manager is at "
                "get_gui_link('home', 'resource/License').")
    return None


# Rules in the answer of get_p5_server, the first call of every session:
# No language is configured: a greeting like "Hi P5" is common in many languages,
# so the user's own sentences decide. In sessions on 2026-11-30 Claude kept
# English after "Hi P5" although the user then wrote German, and all tool
# answers are English.
_LANGUAGE_RULE = (
    "Answer in the language of the user's latest message, in every answer and every "
    "status line. A greeting like 'Hi', 'Hallo', 'OK' or 'yes' shows no language: "
    "answer it in the language you would use with this user without P5 (their "
    "settings, earlier messages), never in English just because P5's data is "
    "English. As soon as the user writes a sentence, use its language and keep it "
    "until the user changes it, also if your earlier answers were in another "
    "language. The knowledge, the data and these notes are English; that does not "
    "change the user's language. ")

# tool answers are followed reliably, the instructions were not (user sessions
# 2026-11-27 to 2026-11-30: other servers named from memory, P5 facts invented
# without reading the knowledge, GUI links offered instead of given, "REST API").
_SERVER_NOTE = _LANGUAGE_RULE + (
    "This is the only P5 server you work with. Never mention other P5 servers or "
    "installations from memory. Before you explain anything about P5 that is not "
    "plain data from this server (licenses, procedures, what a setting means, what P5 "
    "can do), read get_p5_knowledge(); never answer from general knowledge about P5. "
    "When you name a place in the P5 GUI, give it right away as a link from "
    "get_gui_link() and name the button; do not ask whether the user wants the link. "
    "Speak in P5 terms in the user's language: no 'REST', 'API', 'endpoint', 'tool' "
    "or 'MCP'. Names of P5 products, menus, pages, fields and buttons stay exactly "
    "as in the English P5 GUI, in every language (e.g. 'klicke auf **Start now**'); "
    "only the explanation is in the user's language. Names, descriptions and IDs the GUI shows are fine; attribute names "
    "and raw values are not (not 'postDelete ist 0'). If a setting needs explaining, "
    "describe what it does, preferably in the words of the GUI's label and help "
    "texts for that field ('gui' and 'help' in get_p5_config_schema). Mention only "
    "settings that matter for the user's request, not defaults nobody asked about; "
    "explain briefly. If you cannot see something, say so plainly (e.g. 'I can't see that "
    "through my connection to P5') and give the place in the P5 GUI where the user "
    "finds it. Keep the user informed while you work: before a task with several "
    "steps, say in one short sentence what you are going to do. If it takes three or "
    "more steps and your app gives you a tool for task lists, create the list with it "
    "first (the steps in P5 terms, in the user's language) and mark each step as soon "
    "as it is done; the user follows the progress there. Without such a tool, do not "
    "mention it. Between steps write one short line on what you are checking now (e.g. 'Ich sehe mir die "
    "Backup-Pläne an …'), in P5 terms and the user's language, no tool names.")


@mcp.tool(annotations=READ)
def get_p5_api() -> Any:
    """The REST v2 entry point: its areas (config, types, knowledge, operation,
    assistant) and 'extends' – the v1 entry points for operating P5 (start/stop
    plans, selections, restore, jobs, search) with their headers and bodies."""
    body, _ = _v2("GET", "")
    return body


@mcp.tool(annotations=READ)
def get_p5_knowledge(topic: str = "overview") -> str:
    """Read P5 knowledge delivered by this P5 server for its version (Markdown).

    topic:
      "overview"        – start here: how to help users, rules, signpost task → reading
      "manual"          – index of the reference manual
      "manual/<number>" – one manual section, e.g. "manual/2.7" (the file name from
                          the index works too: "manual/2.7-software-licensing.md")
      "gui"             – index of the GUI pages
      "gui/<page>"      – one GUI page (menu path, fields, options), e.g. "gui/system--license_manager"
    "manual/INDEX.md" and "gui/INDEX.md" are the indexes as well.

    The answer starts with a line naming server, P5 version and knowledge revision.
    """
    topic = topic.strip().strip("/")
    if not re.fullmatch(r"overview|manual|gui|(manual|gui)/[\w\-]+(\.[\w\-]+)*", topic):
        raise P5Error("topic must be 'overview', 'manual', 'manual/<number>', 'gui' or 'gui/<page>'.")
    global _OVERVIEW_READ
    prefix = ""
    if topic != "overview" and not _OVERVIEW_READ:
        # The overview has the rules for helping users; Claude skipped it in
        # user sessions, so it comes first, once per process.
        ov, _ = _v2("GET", "/knowledge/overview")
        prefix = ("The overview comes first (read once; it has the rules for helping "
                  f"users), then the topic '{topic}' you asked for.\n\n{ov}\n\n"
                  f"--- {topic} ---\n\n")
    body, headers = _v2("GET", f"/knowledge/{topic}")
    _OVERVIEW_READ = True
    version = headers.get("X-P5-Version", "?")
    revision = headers.get("X-P5-Knowledge-Revision", "?")
    if not isinstance(body, str):
        body = json.dumps(body, indent=1, ensure_ascii=False)
    hint = ""
    if topic.startswith(("manual/", "gui/")):
        hint = ("\n\n[When you name a place of the P5 GUI to the user, give it as a "
                "clickable link from get_gui_link() and name the button on that page; "
                "the menu path only in addition.]")
    return (f"[P5 knowledge from {P5_HOST}:{P5_PORT}, P5 version {version}, "
            f"knowledge revision {revision}]\n\n{prefix}{body}{hint}")


def _v2_name(s: str, what: str) -> str:
    s = (s or "").strip().strip("/")
    if not s or "/" in s or ".." in s:
        raise P5Error(f"{what} must be a single name, e.g. 'pool' or 'rest2-test-ltfs'.")
    return quote(s, safe="")


@mcp.tool(annotations=READ)
def get_p5_config(resource: str | None = None, name: str | None = None,
                  filters: dict | None = None, offset: int | None = None,
                  limit: int | None = None, sub: str | None = None) -> Any:
    """Read the configuration of this P5 server through REST v2 (read only).

    - No arguments: the configuration resources v2 offers (pool, archiveplan,
      backupplan, backuptask, client, device, jukebox, volume, license, …).
    - resource: list its items, e.g. resource="pool". Optional filters as
      {"param": "value"} (v2 names the allowed ones if a filter is wrong, e.g.
      volume: type, pool, jukebox; archiveplan: pool, store, targetIndex;
      backuptask: backupPlan) and paging with offset/limit (follow
      links.next while there is one).
    - resource + name: one item with all attributes and links, e.g.
      resource="pool", name="rest2-test-ltfs".
    - sub: a part below the item, e.g. resource="jukebox", name="sg10", sub="slots".

    Field meanings, options and units are in get_p5_config_schema(resource).
    Never guess what is configured; read it here.
    """
    path = "/config"
    if resource:
        path += "/" + _v2_name(resource, "resource")
        if name:
            path += "/" + _v2_name(name, "name")
            if sub:
                path += "/" + _v2_name(sub, "sub")
    elif name or sub:
        raise P5Error("name and sub need a resource.")
    params = dict(filters or {})
    if offset is not None:
        params["offset"] = offset
    if limit is not None:
        params["limit"] = limit
    if params:
        path += "?" + urlencode({k: str(v) for k, v in params.items()})
    body, _ = _v2("GET", path)
    return body


@mcp.tool(annotations=READ)
def get_p5_config_schema(resource: str | None = None, type: str | None = None) -> Any:
    """Read the field descriptions of a v2 configuration resource: for each field
    its mode (rw, ro, locked, create), datatype, options, default, unit, note and,
    for references, 'ref' (where the valid values are listed). Also the rules for
    the item name (pattern, maxLength).
    'gui' is the field's label in the P5 GUI and 'help' the GUI's own help texts
    (an entry with 'when' applies only then). Use them to name and explain a
    setting to the user; never show the field name itself.

    - No arguments: the resources that have a schema.
    - resource: the types of that resource (e.g. pool → archive.tape, backup.container …).
    - resource + type: the schema of that type, e.g. resource="pool", type="archive.tape".

    GUI pages (get_p5_knowledge("gui/…")) name the attribute behind each field.
    """
    path = "/types"
    if resource:
        path += "/" + _v2_name(resource, "resource")
        if type:
            path += "/" + _v2_name(type, "type")
    elif type:
        raise P5Error("type needs a resource.")
    body, _ = _v2("GET", path)
    return body


@mcp.tool(annotations=WRITE)
def create_p5_config(resource: str, data: dict) -> Any:
    """Create a configuration item through REST v2 (POST config/<resource>).

    data holds "type" (see get_p5_config_schema(resource)), the name if the
    resource has one, and the fields to set; everything else gets P5's defaults.
    v2 checks that the item is valid, not that references (pool, client, index …)
    exist: look them up first with get_p5_config and tell the user.
    Before calling: tell the user what will be created and wait for their yes.
    """
    body, _ = _v2("POST", "/config/" + _v2_name(resource, "resource"), json=data)
    return body


@mcp.tool(annotations=WRITE)
def update_p5_config(resource: str, name: str, changes: dict) -> Any:
    """Change fields of a configuration item through REST v2 (PATCH).
    changes: either flat, e.g. {"status": "Enabled"}, or in the form
    get_p5_config returns ({"attributes": {...}}; identity, fixed, note and links
    are ignored, so a whole read can be written back). name and type cannot be
    changed (400 IMMUTABLE).
    Only the given fields change; a value equal to the stored one is no change.
    Lists (e.g. events, driveList) are replaced as a whole: send the full list.
    Before calling: tell the user what will change and wait for their yes.
    """
    body, _ = _v2("PATCH", f"/config/{_v2_name(resource, 'resource')}/{_v2_name(name, 'name')}",
                  json=changes)
    return body


@mcp.tool(annotations=DESTRUCTIVE)
def delete_p5_config(resource: str, name: str) -> Any:
    """Delete a configuration item through REST v2 (DELETE). P5 refuses with
    409 INUSE while something uses it, and with 405 where deleting is done in
    the GUI (the message says how). Needs the user's explicit yes for this item.
    """
    body, _ = _v2("DELETE", f"/config/{_v2_name(resource, 'resource')}/{_v2_name(name, 'name')}")
    return body if body else {"deleted": f"{resource}/{name}"}


# ── Operations and assistants (prepare → effect → yes → start) ────────────────

_OWN_ORDERS: set[str] = set()  # paths of orders prepared through this MCP server process


def _v2_path(link: str) -> str:
    """Accept a v2 link or path ('operation/…', 'assistant/…'); return '/operation/…'."""
    p = (link or "").strip()
    if "/rest/v2/" in p:
        p = p.split("/rest/v2/", 1)[1]
    p = p.split("?", 1)[0].strip("/")
    # '..' also URL-encoded (%2e%2e): NaviServer would normalize it away
    if not re.fullmatch(r"(operation|assistant)(/[\w.\-%:]+)+", p) or ".." in unquote(p):
        raise P5Error("Expected a v2 link or path below operation/ or assistant/.")
    return "/" + p


@mcp.tool(annotations=READ)
def list_p5_actions() -> Any:
    """What P5 can do through REST v2 besides configuration: operations (inventory,
    labeling) and assistants (set up a container pool, a tape drive or a tape
    library; remove a pool, a drive or a library). Each entry has method, href, what it does ('does') and its body.
    Changes go through a prepare step: prepare_p5_order → show 'effect' → yes →
    start_p5_order. Running jobs, plans, selections and restores are in v1
    (see 'extends' of GET /rest/v2 and the v1 tools)."""
    ops, _ = _v2("GET", "/operation")
    asst, _ = _v2("GET", "/assistant")
    return {"operations": ops.get("operations", ops), "assistants": asst.get("assistants", asst)}


@mcp.tool(annotations=WRITE)
def prepare_p5_order(path: str, body: dict | None = None) -> Any:
    """Prepare a change without carrying it out, e.g.
    path="operation/device/awst0/label-prepare", body={"pool": "…", "erase": false}
    path="operation/jukebox/<name>/label-prepare" (tapes in library slots; body in list_p5_actions)
    path="assistant/container-pool-prepare", body={"usage": "Backup", "directory": "…"}
    path="assistant/pool/<name>/remove-prepare"
    path="assistant/library-prepare" (finds tape libraries P5 does not know yet)
    path="assistant/jukebox/<name>/remove-prepare"
    The answer is an order with 'effect' (what would happen), 'expires' and the
    links 'start' and 'discard'. Show 'effect' to the user in your own words,
    including every warning (e.g. OVERWRITTEN, WITHOUT A DRIVE), and ask for a yes.
    Nothing has changed yet.
    """
    p = _v2_path(path)
    if not p.endswith("-prepare"):
        raise P5Error("path must end with '-prepare' (see list_p5_actions).")
    order, _ = _v2("POST", p, json=body)
    if isinstance(order, dict):
        self_link = (order.get("links") or {}).get("self")
        if self_link:
            _OWN_ORDERS.add(_v2_path(self_link))
    return order


@mcp.tool(annotations=READ)
def get_p5_order(link: str) -> Any:
    """Read an order or setup by its 'self' link: state prepared (with 'effect'),
    started/done (with 'result' or the job in v1)."""
    body, _ = _v2("GET", _v2_path(link))
    return body


@mcp.tool(annotations=DESTRUCTIVE)
def start_p5_order(link: str, body: dict | None = None) -> Any:
    """Carry out an order prepared with prepare_p5_order, by its 'start' link.
    Only after the user said yes to exactly this order's 'effect'. Only orders
    prepared through this MCP server can be started. P5 checks again and refuses
    (409) if something changed since the prepare step. Some starts take a body
    (e.g. a tape drive setup: {"drive": "<name>"}; a library setup:
    {"library": "<name from its field libraries>"}). The answer names the job in v1
    if one runs; follow it with get_job.
    A prepared order expires after a few minutes. Do not mention that to the
    user. If starting fails because it expired (P5 no longer knows it) or because
    something changed (409), prepare it again with the
    same values: if the new 'effect' is the same, start it on the yes already
    given; if it differs, tell the user what changed and ask again."""
    p = _v2_path(link)
    if not p.endswith("/start"):
        raise P5Error("link must be the order's 'start' link.")
    order = p[: -len("/start")]
    if order not in _OWN_ORDERS:
        raise P5Error("This order was not prepared through this MCP server (or the server "
                      "was restarted). Prepare it again with prepare_p5_order and show its effect.")
    result, _ = _v2("POST", p, json=body)
    return result


@mcp.tool(annotations=WRITE)
def discard_p5_order(link: str) -> Any:
    """Discard an order prepared through this MCP server (its 'discard' or 'self'
    link). Not required: orders expire by themselves."""
    p = _v2_path(link)
    if p not in _OWN_ORDERS:
        raise P5Error("Only orders prepared through this MCP server can be discarded.")
    _v2("DELETE", p)
    _OWN_ORDERS.discard(p)
    return {"discarded": p}


@mcp.tool(annotations=WRITE)
def run_p5_inventory(target: str, name: str, body: dict | None = None) -> Any:
    """Start an inventory job (reads labels, writes nothing to media).
    target "device": a stand-alone drive (mounts its medium).
    target "jukebox": a library, body e.g. {"mode": "barcode"} or {"mode": "mount",
    "slots": [1, 2]} (omit slots for all slots; an empty list is refused); the result
    is then in get_p5_config("jukebox", name, sub="slots").
    Tell the user before starting; the job runs in v1 (follow it with get_job)."""
    if target not in ("device", "jukebox"):
        raise P5Error("target must be 'device' or 'jukebox'.")
    result, _ = _v2("POST", f"/operation/{target}/{_v2_name(name, 'name')}/inventory", json=body)
    return result


GUI_MODULES = ("home", "backup", "backup2go", "synchronize", "archive", "restore",
               "agent", "configrestore")


# Valid deep-link routes of the P5 8.1 GUI (P5_MIGRATED_ROUTES in
# lexxapp/lib/start.js). Interim copy until REST v2 delivers the routes itself
# (reported to rest-v2 on 2026-11-28); an unknown route opens the dashboard.
GUI_ROUTES = (
    "gettingstarted", "directindex", "migratesetup",
    *(f"resource/{n}" for n in (
        "BackupPlan", "ArchivePlan", "MigrationPlan", "VerifyPlan", "QueryPlan",
        "ObjectBucket", "LTOKey", "SyncPlan", "ObjectSyncPlan", "Backup2Go", "Client",
        "ObjectStore", "Server", "License", "Workstation", "Filter", "Storagemanager",
        "Pool", "Volume", "Database", "UserPref", "GroupPref", "LoginArea", "Translation")),
    *(f"goto/{n}" for n in (
        "backup_setup", "backup_starter", "backup_overview", "archive_setup",
        "archive_starter", "archive_overview", "sync_setup", "sync_starter",
        "sync_overview", "backup2go_starter", "backup2go_overview",
        "configrestore_setup", "agent_starter", "configrestore_starter",
        "restore_starter")),
    "loginareas/Online/Archive", "loginareas/Online/Synchronize",
    "loginareas/Backup/Restore", "loginareas/Archive/Restore",
    "loginareas/Synchronize/Synchronize",
)


# Told once per server process with the first GUI link: the P5 GUI opens its
# edit dialogs as separate browser windows, which the built-in preview of a
# chat app may not support. The server never changes the app's settings.
_BROWSER_HINT_GIVEN = False
_BROWSER_HINT = ("Tell the user once, in their language, before or with this first link: "
                 "P5 recommends opening the P5 GUI in a separate web browser (not in a "
                 "preview inside the chat app), so that everything works, e.g. the windows "
                 "for editing. They can open the link in their browser (e.g. right-click "
                 "the link) or set their chat app to open links in the default browser. "
                 "Do not change any setting of the chat app yourself.")


@mcp.tool(annotations=READ)
def get_gui_link(module: str, route: str) -> Any:
    """Build a direct link to a page of the P5 GUI (opens after login).

    module: home, backup, synchronize, archive, restore, agent, configrestore
            (the same page exists in several modules, e.g. Client in backup and archive).
    route:  one of the GUI's routes, e.g. resource/Pool, resource/License,
            resource/SyncPlan, goto/backup_overview, goto/sync_overview,
            goto/sync_starter (Getting Started), loginareas/Archive/Restore.
            Unknown routes are refused with the list of valid ones; never guess.
    The link only works if the page is in that module's menu for the user
    (some pages only for admins); otherwise P5 opens the dashboard.
    """
    module = module.strip().lower()
    route = route.strip().strip("/")
    if module not in GUI_MODULES:
        raise P5Error(f"module must be one of: {', '.join(GUI_MODULES)}.")
    if route not in GUI_ROUTES:
        raise P5Error(f"route {route!r} does not exist in the P5 GUI (it would open the "
                      f"dashboard). Valid routes: {', '.join(GUI_ROUTES)}.")
    info = _server_info()
    if not info["deepLinks"]:
        return {"link": None, "gui": info["gui"],
                "note": f"P5 {info['version'] or '?'} has no direct GUI links; open the GUI and "
                        "follow 'Where in the GUI' of the matching GUI page."}
    global _BROWSER_HINT_GIVEN
    result = {"link": f"{SERVER_BASE}/lexxapp/#modul/{module}/{route}",
              "version": info["version"]}
    if not _BROWSER_HINT_GIVEN:
        result["note"] = _BROWSER_HINT
        _BROWSER_HINT_GIVEN = True
    return result


# ── Archive / Entries ─────────────────────────────────────────────────────────

@mcp.tool(annotations=READ)
def get_archive_entry_by_path(client: str, path: str, database: str | None = None) -> Any:
    """Find an archive entry by its original client name and file path.

    Parameters
    ----------
    client: Name of the P5 client where the file resides.
    path: Absolute platform-native path to the file on that client.
    database: Optional archive index name to restrict the search.
    """
    # P5 URL-decodes the path of …/entries once more (extends), so as a query
    # parameter it is encoded twice: here and by httpx. Otherwise a name with a
    # literal %xx would be misread.
    return _req("GET", "/archive/entries",
                params=_b(client=client, path=quote(path, safe="/"), database=database))


@mcp.tool(annotations=READ)
def get_archive_entry(entry_id: str) -> Any:
    """Get detailed information about an archive entry by its ID."""
    return _req("GET", f"/archive/entries/{_seg(entry_id)}")


@mcp.tool(annotations=WRITE)
def update_archive_entry(entry_id: str, meta: list | None = None,
                         clippath: str | None = None) -> Any:
    """Set metadata and/or the clip path of an archive entry. Only what is given
    changes; other keys and the clip stay.

    Parameters
    ----------
    entry_id: ID of the archive entry (raw or URL-encoded).
    meta: [{"key": "<key>", "value": "<value>"}]; keys must be defined in the
        index (get_archive_index_keys), an unknown key is an error.
    clippath: New clip path; if it points to an existing file that file becomes
        the clip. Omit it to keep the current clip.
    """
    if meta is None and clippath is None:
        raise P5Error("Give meta and/or clippath.")
    # P5 reads the metadata from "keys" (rest::ArchiveEntryUpdate), not "meta";
    # with "meta" it answers 200 and changes nothing.
    return _req("PUT", f"/archive/entries/{_seg(entry_id)}",
                json=_b(clippath=clippath, keys=meta))


@mcp.tool(annotations=DESTRUCTIVE)
def delete_archive_entry(entry_id: str) -> Any:
    """Mask an archived file in its archive index (it can no longer be found or
    restored). Directories are not masked. Tell the user which entries will be
    masked and wait for their yes."""
    # Only an indexed entry: masking again is pointless, and on 2026-11-27 a
    # second DELETE coincided with a lost connection (most likely a restart
    # of the test server, not confirmed either way).
    before = _req("GET", f"/archive/entries/{_seg(entry_id)}")
    status = before.get("status") if isinstance(before, dict) else None
    if status != "indexed":
        raise P5Error(f"The entry is not indexed (status {status!r}), so there is "
                      "nothing to mask; it may be masked already.")
    _req("DELETE", f"/archive/entries/{_seg(entry_id)}")
    # v1 answers 200 without a body even when nothing was masked (directories)
    # or on errors (extends): check with GET. A masked entry gives status
    # "unknown" (HTTP 207), a remaining one "indexed".
    after = _req("GET", f"/archive/entries/{_seg(entry_id)}")
    status = after.get("status") if isinstance(after, dict) else None
    if status == "indexed":
        raise P5Error("P5 answered 200, but the entry is still indexed: nothing was "
                      "masked (P5 does not mask directories).")
    return {"masked": True, "status": status}


# ── Archive / Indexes ─────────────────────────────────────────────────────────


@mcp.tool(annotations=WRITE)
def backup_archive_index(index_id: str, filename: str) -> Any:
    """Write a backup copy of an archive index to a file on the server.

    Parameters
    ----------
    index_id: ID of the archive index to back up.
    filename: Output file path on the server.
    """
    return _req("GET", f"/archive/indexes/{_seg(index_id)}", params=_b(filename=filename),
               timeout=SEARCH_TIMEOUT)


@mcp.tool(annotations=WRITE)
def inventory_archive_index(index_id: str, filename: str, attributes: str | None = None) -> Any:
    """Write the archive index inventory to a file.

    Parameters
    ----------
    index_id: ID of the archive index.
    filename: Output file path formatted as '?client:?absolute_path'.
    attributes: Optional tab-separated list of file system attributes to include.
    """
    return _req("PUT", f"/archive/indexes/{_seg(index_id)}", params=_b(filename=filename, attributes=attributes),
               timeout=SEARCH_TIMEOUT)




@mcp.tool(annotations=READ)
def search_archive_index_inventory(
    index_id: str,
    path: str | None = None,
    snapshot: str | None = None,
    strict: bool | None = None,
    no_volume: bool | None = None,
) -> Any:
    """List the contents of a directory in an archive index, similar to 'ls'.

    Shows one tree level at a time. Use 'path' to navigate into subdirectories.
    Each result element contains a link to itself for easy drill-down.

    Parameters
    ----------
    index_id: ID of the archive index to search.
    path: Optional subpath to list, e.g. 'media/images/'. Omit to list the root.
    snapshot: Optional point in time (Unix epoch, see get_archive_index_snapshots):
        the index as it was then; before the first snapshot P5 uses the oldest.
    strict: true hides older but still visible files.
    no_volume: true omits the volumes (faster).

    Example: index_id='Default-Archive', path='media/images/' lists the contents
    of /media/images/ in that index.
    """
    subpath = path.strip("/") if path else ""
    url = f"/archive/indexes/{_seg(index_id)}/inventory/{quote(subpath, safe='/')}/"
    return _req_raw_path(url, extra_headers=_h(
        snapshot=snapshot,
        strict=None if strict is None else str(strict).lower(),
        noVolume=None if no_volume is None else str(no_volume).lower()))


@mcp.tool(annotations=READ)
def search_archive_index(
    index_id: str,
    name: str | None = None,
    path: str | None = None,
    since: int | None = None,
    until: int | None = None,
    snapshot: int | None = None,
    maxresults: int | None = None,
    metadata: dict | None = None,
) -> Any:
    """Search for files in an archive index using SQL-based queries. Results are sorted
    by archive time descending.

    On large indexes a search can take several minutes. Narrow it with path, since/until
    or a specific name pattern where possible.

    Use this tool when the user asks to find specific files in an archive, e.g.
    'find all .mov files archived last month' or 'search for report.pdf in the archive'.

    Parameters
    ----------
    index_id: ID of the archive index to search (archive indexes are listed by
              get_p5_config("database")).

    Results carry no entry IDs; for a restore get the ID with
    get_archive_entry_by_path(client, path).
    name: Filename filter. Supports simple patterns:
          - exact:       'report.pdf'    (matches only this filename)
          - begins-with: 'report_*'      (matches report_2024.pdf, report_final.pdf, ...)
          - contains:    '*.mov'         (matches anything containing '.mov')
          - contains:    '*interview*'   (matches anything containing 'interview')
          '*' only at the start or end (one in the middle is dropped); '%' and
          '_' are LIKE wildcards; no '?' or '[...]'; ASCII case-insensitive;
          NFC only. Default: all files.
    path: Restrict search to this subtree, e.g. '/Users/john/Movies'. Default: entire index.
    since: Only return files archived on or after this Unix epoch timestamp.
    until: Only return files archived on or before this Unix epoch timestamp.
    snapshot: Search the index at this point in time (Unix epoch from get_archive_index_snapshots).
    maxresults: Maximum number of results P5 returns. Default: 200. At most the
              first 50 are listed; 'count' has the number found, 'truncated'
              says more exist.
    metadata: Search by metadata fields as a dict of field_name -> search_term (substring match).
              Use get_archive_index_keys to discover available field names for an index.
              Example: {"description": "Berlin", "user_kunde": "BMW"}
    """
    import json as _json
    params = _b(name=name, path=path or "/", since=since, until=until,
                snapshot=snapshot, maxresults=maxresults)
    if metadata:
        params["metadata"] = _json.dumps(metadata)
    return _shorten_results(_req("GET", f"/archive/indexes/{_seg(index_id)}/search",
                                 params=params, timeout=SEARCH_TIMEOUT))


@mcp.tool(annotations=READ)
def get_archive_index_keys(index_id: str) -> Any:
    """Return all metadata keys defined in an archive index."""
    return _req("GET", f"/archive/indexes/{_seg(index_id)}/keys")


@mcp.tool(annotations=WRITE)
def add_archive_index_keys(index_id: str, keys: list) -> Any:
    """Add metadata keys to an archive index or change their attributes; keys not
    given stay as they are (v1 PUT).

    Parameters
    ----------
    index_id: ID of the archive index.
    keys: [{"key": "<name>", "type": "C" | "N", "meta": [{"attribute": …, "value": …}]}]
        type goes at the top of each key, not into meta: P5 rejects a "type"
        attribute in meta ("can't set attribute 'type'"), which get_archive_index_key
        includes, so drop it from meta when reusing a read definition.
    """
    return _req("PUT", f"/archive/indexes/{_seg(index_id)}/keys", json={"keys": keys})


@mcp.tool(annotations=DESTRUCTIVE)
def replace_archive_index_keys(index_id: str, keys: list) -> Any:
    """Set the metadata keys of an archive index to exactly the given list (v1 POST):
    keys not in the list are DELETED.
    To add or change single keys use add_archive_index_keys. Before calling: read
    get_archive_index_keys, tell the user which keys would be deleted and wait for
    their yes.

    Parameters
    ----------
    index_id: ID of the archive index.
    keys: the complete list, [{"key": "<name>", "type": "C" | "N", "meta": [...]}]
        type at the top of each key, not in meta (drop the "type" attribute
        get_archive_index_key returns).
    """
    return _req("POST", f"/archive/indexes/{_seg(index_id)}/keys", json={"keys": keys})


@mcp.tool(annotations=READ)
def get_archive_index_key(index_id: str, key_id: str) -> Any:
    """Get detailed information about a specific key in an archive index."""
    return _req("GET", f"/archive/indexes/{_seg(index_id)}/keys/{_seg(key_id)}")


@mcp.tool(annotations=DESTRUCTIVE)
def delete_archive_index_key(index_id: str, key_id: str) -> Any:
    """Delete a user-defined key from an archive index."""
    return _req("DELETE", f"/archive/indexes/{_seg(index_id)}/keys/{_seg(key_id)}")


@mcp.tool(annotations=READ)
def get_archive_index_snapshots(index_id: str) -> Any:
    """Return all snapshots (Unix epoch timestamps) contained in an archive index."""
    return _req("GET", f"/archive/indexes/{_seg(index_id)}/snapshots")


# ── Archive / Plans ───────────────────────────────────────────────────────────

@mcp.tool(annotations=READ)
def get_archive_overview() -> Any:
    """Return a high-level overview of all P5 Archive plans including last run status."""
    return _req("GET", "/archive/overview")


@mcp.tool(annotations=DESTRUCTIVE)
def start_archive_plan(
    plan_id: str,
    action: str,
    time: str | None = None,
    delete: bool | None = None,
    client: str | None = None,
    job_id: str | None = None,
) -> Any:
    """Submit an archive plan for execution and return the resulting Job ID.

    Can delete user data: read the plan first with get_p5_config("archiveplan", <name>);
    with postDelete 1–3 P5 deletes the original files after archiving them.
    Tell the user before starting and wait for their yes.

    Parameters
    ----------
    plan_id: ID of the archive plan.
    action: Operation to execute: 'submit', 'run', or 'verify'. 'verify' checks
        the job's files as the plan's postVerify says; with postVerify off
        nothing is checked and the job still ends with success and 0 files
        (read the plan first and tell the user).
    time: Use 'now' to start immediately instead of at the scheduled time.
    delete: Only with action='run': true DELETES the original files after
        archiving them. Name this to the user and wait for their explicit yes.
    client: Client ID for verification (only with action='verify').
    job_id: Job ID for verification (only with action='verify').
    """
    return _req("POST", f"/archive/plans/{_seg(plan_id)}",
                params=_b(action=action, time=time, delete=delete,
                          client=client, jobId=job_id))


@mcp.tool(annotations=DESTRUCTIVE)
def stop_archive_plan(plan_id: str) -> Any:
    """Stop a running archive plan or remove it from the execution schedule."""
    return _req("DELETE", f"/archive/plans/{_seg(plan_id)}")


def _normalize_archive_paths(paths: list) -> list:
    """Append '*' to any path ending with '/' so folders are archived recursively."""
    result = []
    for entry in paths:
        p = dict(entry)
        if isinstance(p.get("path"), str) and p["path"].endswith("/"):
            p["path"] = p["path"] + "*"
        result.append(p)
    return result


@mcp.tool(annotations=DESTRUCTIVE)
def run_archive_selection(
    plan_id: str,
    client: str,
    paths: list | None = None,
    indexroot: str | None = None,
    inputfile: str | None = None,
    outputfile: str | None = None,
    addabsolute: bool | None = None,
    time: str | None = None,
    onjobactivation: str | None = None,
    onjobcompletion: str | None = None,
    onfiledeletion: str | None = None,
    level: str | None = None,
    description: str | None = None,
) -> Any:
    """Create a temporary archive selection and immediately start the archive job.

    Can delete user data: read the plan first with get_p5_config("archiveplan", <name>);
    with postDelete 1–3 P5 deletes the original files after archiving them.
    Tell the user before starting and wait for their yes.

    Parameters
    ----------
    plan_id: ID of the archive plan to use.
    client: Client ID where the files to archive reside.
    paths: List of path objects to archive. Each object has a required 'path' key and an
        optional 'meta' list of {key, value} pairs. Path conventions:
        - End with '/' for recursive folder archiving, e.g. '/data/project/' —
          the trailing '*' is appended automatically.
        - End with '*' explicitly if preferred, e.g. '/data/project/*'.
        - A bare file path (no trailing '/' or '*') adds only that single file.
    indexroot: Optional path prefix for indexing all archived files under.
    inputfile: Input file listing paths (must be paired with outputfile).
    outputfile: Output file for results (must be paired with inputfile).
    addabsolute: If True, add paths to the index as-is without prefix stripping.
    time: Use 'now' or '0' to start immediately.
    onjobactivation: Command to run just before the job starts.
    onjobcompletion: Command to run immediately after the job completes.
    onfiledeletion: Command to run after each file is deleted.
    level: Archive level: 'full' or 'increment'.
    description: Custom job title shown in the job monitor.
    """
    if paths is not None:
        paths = _normalize_archive_paths(paths)
    return _req("POST", f"/archive/plans/{_seg(plan_id)}/archiveselections",
                params=_b(client=client, indexroot=indexroot, inputfile=inputfile,
                          outputfile=outputfile, addabsolute=addabsolute, time=time),
                json=_b(paths=paths, onjobactivation=onjobactivation,
                        onjobcompletion=onjobcompletion, onfiledeletion=onfiledeletion,
                        level=level, description=description))


# ── Backup / Plans ────────────────────────────────────────────────────────────

@mcp.tool(annotations=READ)
def get_backup_overview() -> Any:
    """Return a high-level overview of all P5 Backup plans including last run status."""
    return _req("GET", "/backup/overview")


@mcp.tool(annotations=WRITE)
def start_backup_plan(
    plan_id: str,
    backupevent: str,
    operation: str | None = None,
    backuptask: str | None = None,
    sizelimit: int | None = None,
) -> Any:
    """Start a backup plan ('startnow' or 'dryrun') for one of its events.
    All tasks of the plan must be Enabled, otherwise P5 cannot schedule the start.

    Parameters
    ----------
    plan_id: ID of the backup plan.
    backupevent: Event ID of the plan (events[].id in get_p5_config("backupplan", plan_id)).
    operation: 'startnow' (default) or 'dryrun'.
    backuptask: Backup task ID; defaults to 'ALL'.
    sizelimit: Limit backup size in bytes (only for 'startnow').
    """
    return _req("POST", f"/backup/plans/{_seg(plan_id)}",
                params=_b(operation=operation, backupevent=backupevent,
                          backuptask=backuptask, sizelimit=sizelimit))


# ── General / Clients ─────────────────────────────────────────────────────────


@mcp.tool(annotations=WRITE)
def ping_client(client_id: str, timeout: int | None = None) -> Any:
    """Test the connection to a P5 client. Returns {"reachable": true} when the
    client answered. Otherwise a tool error with P5's reason: 502 network
    connection problem, 401 wrong username/password, 409 client is disabled,
    422 wrong client version, 404 unknown client.

    Parameters
    ----------
    client_id: Name of the client (get_p5_config("client")).
    timeout: Optional connection timeout in seconds.
    """
    # P5 answers 200 with an empty body when the client answered (rest::ClientPing).
    _req("POST", f"/general/clients/{_seg(client_id)}", params=_b(timeout=timeout))
    return {"reachable": True}


# ── General / Jobs ────────────────────────────────────────────────────────────

@mcp.tool(annotations=READ)
def get_job_history(
    jtype: str = "any",
    period: str = "12hour",
    since: str = "",
    until: str = "",
    result: str = "any",
    client: str = "",
    description: str = "",
    sort: str = "-timeCompleted",
    offset: int = 0,
    limit: int = 100,
) -> Any:
    """Query job history with rich filtering and pagination. Returns full job details inline.

    Parameters
    ----------
    jtype: Job type filter. One of: any, BackupJobGroup, ArchiveJobGroup, SyncJobGroup,
           ObjectSyncJobGroup, MigrationJobGroup, QueryJobGroup, RestoreJobGroup,
           WorkstationBackupJobGroup.
    period: Relative time window: 12hour (default), today, yesterday, pastweek, threemonth.
            Ignored when since/until are provided.
    since: Start of time range as Unix epoch or parseable datetime string.
    until: End of time range as Unix epoch or parseable datetime string.
    result: Status filter. One of: any (default), completed, error, warning, break.
    client: Filter by client name (exact match).
    description: Substring match against job description. Pass the search term as-is,
                 e.g. 'ESX', 'Daily Backup'. * ? [ ] are taken literally, not as
                 wildcards.
    sort: Sort field, prefix with - for descending (default: -timeCompleted).
    offset: Pagination offset (default: 0).
    limit: Max results per page (default: 100).

    Each returned job includes: name, description, result, client, owner, timeStarted,
    timeCompleted, duration (seconds), jtype, pool, level, numFiles, numKbytes,
    numFailed, filesTotal, kbytesTotal, userCancel, noticed.
    """
    params = _b(jtype=jtype, period=period, since=since, until=until,
                result=result, client=client, description=description,
                sort=sort, offset=offset, limit=limit) or {}
    return _req("GET", "/general/jobhistory",
                params={k: v for k, v in params.items() if v != ""})


@mcp.tool(annotations=READ)
def get_jobs(filter: str | None = None, lastdays: int | None = None) -> Any:
    """Return the IDs of the jobs tracked by P5 (only IDs, no details).

    Use it for running and pending jobs. For finished jobs (what failed,
    what ran when) use get_job_history: it returns times, client, pool and
    result of all jobs in one call.

    Parameters
    ----------
    filter: Job state filter: 'all', 'completed', 'failed', 'pending', 'running', or 'warning'.
    lastdays: Limit results to jobs from the last N days (0 = today only).
    """
    return _req("GET", "/general/jobs", params=_b(filter=filter, lastdays=lastdays))


@mcp.tool(annotations=READ)
def get_job(job_id: str) -> Any:
    """Get state and result of one job (no times, no error cause).

    Times are in get_job_history; why a finished job failed is in
    get_job_protocol, a running job's progress in get_job_report.
    Only running jobs and jobs that ended completed, failed or with warning in
    the last 366 days are found (rest::CheckJob). A cancelled job (break) or an
    older one gives 404 here and in protocol/report/inventory; it is listed in
    get_job_history (cancelled: result 'break', userCancel true).
    'completion' is the result only when status is 'completed'; before that
    (scheduled, pending, running) P5 shows 'failure' as a placeholder.
    """
    job = _req("GET", f"/general/jobs/{_seg(job_id)}")
    # 2026-11-30: Claude reported a scheduled job as "last run failed" because P5
    # shows completion "failure" until a job has ended. The value stays as P5
    # sends it; the note says how to read it.
    # P5 8.1 leaves completion empty before the end (decided 2026-12-01); the note
    # is only for P5 versions that still send the placeholder.
    if isinstance(job, dict) and job.get("status") not in (None, "completed") \
            and job.get("completion") == "failure":
        job = {**job, "note": f"The job has not ended (status {job['status']!r}): "
                              "'completion' is not a result yet; P5 shows 'failure' "
                              "until the job is completed. Results of earlier runs "
                              "are in get_job_history."}
    return job


@mcp.tool(annotations=DESTRUCTIVE)
def stop_job(job_id: str) -> Any:
    """Cancel a running job or remove a scheduled job from the execution queue.
    Tell the user which job will be stopped and wait for their yes. Afterwards
    the job is in get_job_history with result 'break' (get_job gives 404)."""
    # P5 answers 200 with an empty body.
    _req("DELETE", f"/general/jobs/{_seg(job_id)}")
    return {"stopped": str(job_id)}


@mcp.tool(annotations=WRITE)
def get_job_inventory(job_id: str, filename: str, attributes: str | None = None) -> Any:
    """Write a list of files saved by a job to an output file.

    Parameters
    ----------
    job_id: ID of the completed job.
    filename: Output file path formatted as '?client:?path'.
    attributes: Optional tab-separated list of attributes or metadata fields to include.
    """
    return _req("GET", f"/general/jobs/{_seg(job_id)}/inventory",
                params=_b(filename=filename, attributes=attributes),
               timeout=SEARCH_TIMEOUT)


@mcp.tool(annotations=READ)
def get_job_protocol(
    job_id: str,
    format: str | None = None,
    archiveentry: str | None = None,
    filename: str | None = None,
) -> Any:
    """Return the completion protocol for a finished job.

    Parameters
    ----------
    job_id: ID of the completed job.
    format: Output format (default: human-readable text).
    archiveentry: Archive entry resource (optional).
    filename: If set, redirect output to this file (only for certain formats).
    """
    return _req("GET", f"/general/jobs/{_seg(job_id)}/protocol",
                params=_b(format=format, archiveentry=archiveentry, filename=filename),
               timeout=SEARCH_TIMEOUT)


@mcp.tool(annotations=READ)
def get_job_report(job_id: str) -> Any:
    """Return a human-readable progress report for a currently running job."""
    return _req("GET", f"/general/jobs/{_seg(job_id)}/report")


# ── General / Jukeboxes ───────────────────────────────────────────────────────


@mcp.tool(annotations=DESTRUCTIVE)
def reset_jukebox(jukebox_id: str) -> Any:
    """Perform a hardware reset of a jukebox, forcefully unloading all drives.
    Use with caution — this is a disruptive operation."""
    return _req("DELETE", f"/general/jukeboxes/{_seg(jukebox_id)}")


# ── General / Volumes ─────────────────────────────────────────────────────────


@mcp.tool(annotations=WRITE)
def inventory_volume(volume_id: str, filename: str, attributes: str | None = None) -> Any:
    """Write a list of all files on a volume to an output file.

    Parameters
    ----------
    volume_id: ID of the volume to inventory.
    filename: Output file path formatted as '?client:?absolute_path'.
    attributes: Optional tab-separated list of attributes to include.
    """
    return _req("POST", f"/general/volumes/{_seg(volume_id)}",
                params=_b(filename=filename, attributes=attributes),
               timeout=SEARCH_TIMEOUT)


@mcp.tool(annotations=READ)
def get_volume_jobs(volume_id: str) -> Any:
    """Return the list of jobs associated with a specific volume."""
    return _req("GET", f"/general/volumes/{_seg(volume_id)}/jobs")


# ── ObjectSync / Plans ────────────────────────────────────────────────────────

@mcp.tool(annotations=READ)
def get_objsync_overview() -> Any:
    """Return a brief overview of the current Object Synchronize state for all plans."""
    return _req("GET", "/objsync/overview")


@mcp.tool(annotations=DESTRUCTIVE)
def start_objsync_plan(plan_id: str, action: str, time: str | None = None) -> Any:
    """Execute an Object Synchronize plan.

    Can delete user data: read the plan first with get_p5_config("objectsyncplan", <name>);
    a mirror run (delete) deletes in the target what is no longer in the source.
    Tell the user before starting and wait for their yes.
    A run covers all source folders of the plan; P5 has no partial run for
    object sync (a v1 selection is ignored). For part of a folder use a plan
    with exactly that folder.

    Parameters
    ----------
    plan_id: ID of the plan to start.
    action: Either 'run' (immediate) or 'submit' (scheduled).
    time: Use 'now' or '0' to override the scheduled execution time.
    """
    return _req("POST", f"/objsync/plans/{_seg(plan_id)}", params=_b(action=action, time=time))


@mcp.tool(annotations=DESTRUCTIVE)
def stop_objsync_plan(plan_id: str) -> Any:
    """Cancel a running Object Synchronize plan or remove it from the schedule."""
    return _req("DELETE", f"/objsync/plans/{_seg(plan_id)}/stop")


# ── ObjectSync / Selections ──────────────────────────────────────────────────




# ── Restore ───────────────────────────────────────────────────────────────────

@mcp.tool(annotations=DESTRUCTIVE)
def run_restore_selection(
    client: str,
    entries: list | None = None,
    searches: list | None = None,
    addfromfile: str | None = None,
    addfromvolume: str | None = None,
    relocate: str | None = None,
    time: str | None = None,
    onjobactivation: str | None = None,
    onjobcompletion: str | None = None,
    onfilecreation: str | None = None,
    description: str | None = None,
) -> Any:
    """Create a temporary restore selection and run the corresponding restore job.

    Parameters
    ----------
    Before calling: tell the user which files go where and wait for their yes.
    Restore into a new directory (relocate) unless the user explicitly wants the
    original place; existing files are kept as versions.

    client: Client ID where files will be restored (required).
    entries: Archive or backup entries to restore. Each item can be either a dict
        with an "ID" key (e.g. {"ID": "Default-Archive#L1VzZXJz..."}) or a plain
        entry ID string — strings are wrapped automatically. IDs come from
        get_archive_entry_by_path / search_archive_index (archive) or from
        get_backup_entry_by_path / search_backup_index / get_backup_index_inventory
        (backup; one ID stands for one snapshot). URL-encoded IDs are decoded.
    searches: List of search criteria objects to resolve entries.
    addfromfile: Path to an input file listing entries to restore.
    addfromvolume: Volume ID — restores all files from this volume.
    relocate: Existing folder on the target client for the restored files. P5
        does not create it, and you do not create it either (no other tool,
        no own file access): ask the user to create it, or offer the original
        location. Afterwards check the job: it can end "completed" without
        restoring anything (numFiles in get_job_history, get_job_protocol).
    time: Use 'now' or '0' to start immediately.
    onjobactivation: Command to run before the restore job starts.
    onjobcompletion: Command to run after the restore job completes.
    onfilecreation: Command to run after each file is restored.
    description: Custom job title shown in the job monitor.
    """
    if entries is not None:
        entries = [e if isinstance(e, dict) else {"ID": e} for e in entries]
        # v1 returns IDs URL-encoded (archive/entries); P5 expects them raw.
        # Raw IDs are <index>#<base64> and never contain '%'.
        entries = [{**e, "ID": unquote(e["ID"])} if isinstance(e.get("ID"), str)
                   and "%" in e["ID"] else e for e in entries]
    return _req("POST", "/restore/restoreselections",
                # Query parameters (allowed, see extends): P5 does not URL-decode
                # relocate, so a header could not carry a path with an umlaut.
                params=_b(client=client, relocate=relocate, time=time),
               json=_b(entries=entries, searches=searches,
                        addfromfile=addfromfile, addfromvolume=addfromvolume,
                        onjobactivation=onjobactivation, onjobcompletion=onjobcompletion,
                        onfilecreation=onfilecreation, description=description))


# ── Backup / Indexes and entries (find what to restore) ──────────────────────

@mcp.tool(annotations=READ)
def get_backup_indexes() -> Any:
    """Backup indexes, one per client (bsx_<client>), with links to snapshots,
    inventory and search."""
    return _req("GET", "/backup/indexes")


@mcp.tool(annotations=READ)
def get_backup_index_snapshots(index_id: str) -> Any:
    """Snapshots of a backup index, newest first. Each ID is a Unix epoch time
    (convert it for the user)."""
    return _req("GET", f"/backup/indexes/{quote(index_id, safe='')}/snapshots")


@mcp.tool(annotations=READ)
def get_backup_index_inventory(index_id: str, path: str = "/", snapshot: int | None = None,
                               no_volume: bool | None = None) -> Any:
    """List one folder of a backup index at a snapshot (default: the latest).
    Each entry has its restore ID, type, size, times and volumes.
    snapshot is a point in time (Unix epoch): P5 uses the snapshot valid then, the
    oldest for a time before the first one; the answer's 'snapshot' names the
    one used, compare it with what the user asked for.
    """
    sub = "/" + path.strip("/") if path.strip("/") else ""
    return _req("GET", f"/backup/indexes/{quote(index_id, safe='')}/inventory{quote(sub)}",
                params=_b(snapshot=snapshot,
                          noVolume=None if no_volume is None else str(no_volume).lower()))


# A search may return tens of thousands of entries (2026-11-30: "*.png" with
# maxresults 100000 gave 24 MB of text, the slowest answer of the session).
# Claude gets the complete count and only the first SHOWN_RESULTS entries.
SHOWN_RESULTS = 50


def _shorten_results(body: Any) -> Any:
    if not isinstance(body, dict) or not isinstance(body.get("results"), list):
        return body
    results = body["results"]
    if len(results) <= SHOWN_RESULTS:
        return body
    more = " (and more exist beyond maxresults)" if body.get("truncated") else ""
    return {**body, "results": results[:SHOWN_RESULTS], "shown": SHOWN_RESULTS,
            "note": f"{len(results)} entries found{more}; only the first "
                    f"{SHOWN_RESULTS} are listed. For a number, 'count' is enough; to "
                    "list files, narrow the search (path, name, since/until)."}


@mcp.tool(annotations=READ)
def search_backup_index(index_id: str, name: str | None = None, path: str | None = None,
                        since: int | None = None, until: int | None = None,
                        snapshot: int | None = None, maxresults: int | None = None,
                        no_volume: bool | None = None) -> Any:
    """Search a backup index at a snapshot (default: the latest).
    name: pattern on the file name (default *): '*' only at the start or end,
    '%' and '_' are LIKE wildcards, no '?' or '[...]', ASCII case-insensitive,
    NFC only. path: subtree (default /); since/until: backup time (btime) as
    Unix epoch; maxresults: default 200 (P5 stops there; 'truncated' says more
    exist). At most the first 50 entries are listed, 'count' has the number found.
    snapshot is a point in time (Unix epoch): P5 uses the snapshot valid then, the
    oldest for a time before the first one; the answer's 'snapshot' names the
    one used, compare it with what the user asked for.
    """
    # Sent as query parameters (allowed for v1 parameters, see extends): the
    # search does not URL-decode name and path, so a header could not carry a
    # path with a space or a name with an umlaut.
    return _shorten_results(_req(
        "GET", f"/backup/indexes/{quote(index_id, safe='')}/search",
        params=_b(name=name, path=path, since=since,
                  until=until, snapshot=snapshot, maxresults=maxresults,
                  noVolume=None if no_volume is None else str(no_volume).lower()),
        timeout=SEARCH_TIMEOUT))


@mcp.tool(annotations=READ)
def get_backup_entry_by_path(client: str, path: str, snapshot: int | None = None,
                             database: str | None = None) -> Any:
    """Look up a backed-up file or folder of a client by its absolute path, at a
    snapshot (default: the latest). Returns its restore ID."""
    return _req("GET", "/backup/entries",
                # P5 URL-decodes the path of …/entries once more (extends), so
                # as a query parameter it is encoded twice: here and by httpx.
                params=_b(client=client, path=quote(path, safe="/"), snapshot=snapshot,
                         database=database))


# ── Synchronize / Plans ───────────────────────────────────────────────────────

@mcp.tool(annotations=READ)
def get_sync_overview() -> Any:
    """Return a brief overview of the current Synchronize state for all plans."""
    return _req("GET", "/synchronize/overview")


@mcp.tool(annotations=DESTRUCTIVE)
def start_sync_plan(
    plan_id: str,
    action: str,
    time: str | None = None,
    delete: bool | None = None,
) -> Any:
    """Execute a Synchronize plan ('run' or 'submit').

    Can delete user data: read the plan first with get_p5_config("syncplan", <name>);
    transfer "move" deletes in the source, a mirror run (delete) deletes in the target
    what is no longer in the source. Tell the user before starting and wait for their yes.

    Parameters
    ----------
    plan_id: ID of the plan to start.
    action: Either 'run' or 'submit'.
    time: Use 'now' or '0' to override the scheduled time.
    delete: If set, trigger an additional delete pass on the target directory.
    """
    return _req("POST", f"/synchronize/plans/{_seg(plan_id)}",
                params=_b(action=action, time=time, delete=delete))


@mcp.tool(annotations=DESTRUCTIVE)
def stop_sync_plan(plan_id: str) -> Any:
    """Cancel a running Synchronize plan or remove it from the schedule."""
    return _req("DELETE", f"/synchronize/plans/{_seg(plan_id)}/stop")


# ── Synchronize / Selections ─────────────────────────────────────────────────


@mcp.tool(annotations=DESTRUCTIVE)
def run_sync_selection(
    plan_id: str,
    time: str | None = None,
    paths: list | None = None,
    onjobactivation: str | None = None,
    onjobcompletion: str | None = None,
) -> Any:
    """Create a temporary Sync selection and immediately submit the Sync job.

    Can delete user data: read the plan first with get_p5_config("syncplan", <name>);
    transfer "move" deletes in the source, a mirror run (delete) deletes in the target
    what is no longer in the source. Tell the user before starting and wait for their yes.

    Parameters
    ----------
    plan_id: ID of the Synchronize plan.
    time: Use 'now' or '0' to start immediately.
    paths: List of directory path strings to synchronize.
    onjobactivation: Command to run before the job starts.
    onjobcompletion: Command to run after the job completes.
    """
    return _req("POST", f"/synchronize/plans/{_seg(plan_id)}/syncselections",
                params=_b(time=time),
               json=_b(paths=paths, onjobactivation=onjobactivation,
                        onjobcompletion=onjobcompletion))


if __name__ == "__main__":
    mcp.run()
