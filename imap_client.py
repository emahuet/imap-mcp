"""imap-tools wrapper: one connection per operation, no shared state.

Each function opens its own IMAP session through `open_mailbox` and closes it
at the end. This is simple on purpose: no pool, no cache. MCP tools are
stateless, so this model fits well.

By default, no operation changes the state of the messages on the server
(no automatic \\Seen flag).
"""

from contextlib import contextmanager
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from typing import Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from imap_tools import AND, MailBox, MailBoxUnencrypted

from config import AccountConfig


@contextmanager
def open_mailbox(account: AccountConfig, folder: str = "INBOX") -> Iterator[MailBox]:
    """Open an IMAP connection and select a folder.

    Uses SSL if `account.ssl` is True (the default, port 993).
    The connection is closed automatically when the `with` block exits.

    Args:
        account: Account configuration (host, port, username, password, ssl).
        folder: Folder to select when opening (default INBOX).

    Yields:
        The connected MailBox object, ready for fetch/search/uids/etc.
    """
    cls = MailBox if account.ssl else MailBoxUnencrypted
    with cls(account.host, port=account.port).login(
        account.username, account.password, initial_folder=folder
    ) as mb:
        yield mb


def list_folders(account: AccountConfig) -> list[dict]:
    """List every IMAP folder of an account.

    Args:
        account: Account configuration.

    Returns:
        List of dicts {name, delim, flags}. `delim` is the hierarchy
        separator of the server (often '.' or '/'). `flags` holds the IMAP
        attributes of the folder (e.g. \\HasChildren, \\Noselect).
    """
    with open_mailbox(account) as mb:
        return [
            {"name": f.name, "delim": f.delim, "flags": list(f.flags)}
            for f in mb.folder.list()
        ]


# Generic names -> SPECIAL-USE attribute (RFC 6154). Used when an account
# names its folders differently (a French Outlook uses "Éléments envoyés"
# for Sent).
SPECIAL_USE_ALIASES = {
    "sent": "\\Sent",
    "drafts": "\\Drafts",
    "trash": "\\Trash",
    "junk": "\\Junk",
    "spam": "\\Junk",
    "archive": "\\Archive",
}


def pick_folder(folders: list[tuple[str, tuple]], wanted: str) -> str | None:
    """Pick the real folder name from a requested name.

    Exact name present -> that name. Otherwise, if the requested name is a
    generic alias (Sent, Drafts...), the folder carrying the matching
    SPECIAL-USE attribute. Otherwise None.

    Args:
        folders: List of (name, flags) as returned by the server.
        wanted: Name requested by the caller.
    """
    names = [name for name, _ in folders]
    if wanted in names:
        return wanted
    flag = SPECIAL_USE_ALIASES.get(wanted.lower())
    if flag is None:
        return None
    for name, flags in folders:
        if any(f.lower() == flag.lower() for f in flags):
            return name
    return None


def search_charset(query) -> str:
    """UTF-8 if the query holds a non-ASCII character, else US-ASCII.

    imap-tools encodes in US-ASCII by default and fails on an accent
    ("créances"). UTF-8 is used only when needed, so as not to upset a
    server that would refuse CHARSET UTF-8 on a simple query.
    """
    return "US-ASCII" if str(query).isascii() else "UTF-8"


def _header(msg, name: str) -> str | None:
    """Return the value of a raw header of the message, or None if absent.

    `msg.headers` is a dict {lowercase_name: (value, ...)}. The value is
    unfolded (RFC 822 unfolding): folding line breaks and repeated spaces are
    collapsed into a single space, so that References / In-Reply-To can be
    reused as is.
    """
    values = msg.headers.get(name.lower())
    if not values:
        return None
    joined = " ".join(v for v in values if v)
    return " ".join(joined.split()) or None


def _build_query(
    unseen: bool | None,
    from_: str | None,
    to: str | None,
    subject: str | None,
    body: str | None,
    since: date | None,
    before: date | None,
    flagged: bool | None = None,
    answered: bool | None = None,
    text: str | None = None,
):
    """Build an AND search object from optional filters.

    Missing criteria (None or empty) are not added to the query.
    If no criterion is given, returns AND(all=True) (matches everything).
    An empty or blank `text` is not ignored: it raises ValueError.
    """
    criteria: dict = {}
    if unseen is True:
        criteria["seen"] = False
    elif unseen is False:
        criteria["seen"] = True
    if from_:
        criteria["from_"] = from_
    if to:
        criteria["to"] = to
    if subject:
        criteria["subject"] = subject
    if body:
        criteria["body"] = body
    if since:
        criteria["date_gte"] = since
    if before:
        criteria["date_lt"] = before
    if flagged is not None:
        criteria["flagged"] = flagged
    if answered is not None:
        criteria["answered"] = answered
    if text is not None:
        # One IMAP TEXT criterion per word: the server must match every word.
        criteria["text"] = _text_words(text)
    return AND(**criteria) if criteria else AND(all=True)


# Straight and typographic quotes (double and single) stripped from the edges
# of each word; an apostrophe inside a word (l'EDF) is kept.
_TEXT_QUOTES = '"\u201c\u201d\u00ab\u00bb\'\u2018\u2019\u201e\u201a\u2039\u203a'


def _text_words(text: str) -> list[str]:
    """Split a full-text search into words, without surrounding quotes.

    Raises ValueError when the text is blank or holds no word once the quotes
    are removed.
    """
    if not text.strip():
        raise ValueError("'text' must not be empty or blank")
    words = [w.strip(_TEXT_QUOTES) for w in text.split()]
    words = [w for w in words if w]
    if not words:
        raise ValueError("'text' must contain at least one word besides quotes")
    return words


def resolve_text(text: str | None, query: str | None) -> str | None:
    """Return the full-text search value from `text` or its alias `query`.

    Returns None when neither is given. Raises ValueError when a given value
    is empty, blank or made of quotes only, or when both are given with
    different words (spacing, quotes and word order are ignored in the
    comparison, since the IMAP search does not depend on them).
    """
    if text is None and query is None:
        return None
    for name, value in (("text", text), ("query", query)):
        if value is not None and not value.strip():
            raise ValueError(f"'{name}' must not be empty or blank")
    words = _text_words(text if text is not None else query)
    if text is not None and query is not None and sorted(_text_words(query)) != sorted(words):
        raise ValueError(
            "'text' and 'query' are aliases and must not have different values"
        )
    # Normalized form: same value for text, query, or both, whatever the
    # spacing and quotes.
    return " ".join(words)


def search_emails(
    account: AccountConfig,
    folder: str,
    limit: int,
    headers_only: bool,
    unseen: bool | None = None,
    from_: str | None = None,
    to: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    since: date | None = None,
    before: date | None = None,
    mark_seen: bool = False,
    flagged: bool | None = None,
    answered: bool | None = None,
    text: str | None = None,
) -> list[dict]:
    """Search messages with combinable criteria (newest first).

    By default does not change the \\Seen state. To mark the fetched messages
    as read, pass `mark_seen=True` explicitly.

    Args:
        account: Account configuration.
        folder: Folder to scan. A generic name (Sent, Drafts, Trash, Junk,
            Archive) missing from the account is resolved through its
            SPECIAL-USE attribute (e.g. "Éléments envoyés" for Sent).
        limit: Maximum number of results (newest first).
        headers_only: If True, does not download the body (faster, cheaper).
        unseen: True = unread only, False = read only, None = all.
        from_: Substring on the sender (server-side filter).
        to: Substring on the recipient (server-side filter).
        subject: Substring on the subject.
        body: Substring on the body (slow on the server).
        since: Inclusive minimum date.
        before: Exclusive maximum date.
        mark_seen: If True, marks the returned messages as read (default False).
        flagged: True = flagged (\\Flagged) only, False = not flagged, None = all.
        answered: True = answered (\\Answered) only, False = not answered, None = all.
        text: Full-text search (IMAP TEXT) on headers and body; each word
            must be present.

    Returns:
        List of dicts {uid, message_id, date, from, to, subject, flags, size}.
        `message_id` is the RFC 822 Message-ID (with angle brackets), usable
        as is as `in_reply_to` in save_draft. If `headers_only=False`, each
        dict also holds `text_preview` (first 500 characters of the text or
        HTML).
    """
    query = _build_query(
        unseen, from_, to, subject, body, since, before, flagged, answered, text
    )
    results: list[dict] = []
    with open_mailbox(account) as mb:
        folders = [(f.name, tuple(f.flags)) for f in mb.folder.list()]
        real = pick_folder(folders, folder)
        if real is None:
            raise ValueError(f"Folder not found on {account.username}: {folder}")
        mb.folder.set(real)
        for msg in mb.fetch(
            query,
            charset=search_charset(query),
            limit=limit,
            reverse=True,
            headers_only=headers_only,
            mark_seen=mark_seen,
        ):
            item = {
                "uid": msg.uid,
                "message_id": _header(msg, "Message-ID"),
                "date": msg.date.isoformat() if msg.date else None,
                "from": msg.from_,
                "to": list(msg.to),
                "subject": msg.subject,
                "flags": list(msg.flags),
                "size": msg.size_rfc822,
            }
            if not headers_only:
                item["text_preview"] = (msg.text or html_to_text(msg.html))[:500]
            results.append(item)
    return results


def get_email(
    account: AccountConfig,
    uid: str,
    folder: str = "INBOX",
    include_html: bool = False,
    max_chars: int | None = None,
) -> dict:
    """Fetch the content of a message by UID without marking it as read.

    The `text` field is the text/plain part, or else the text extracted from
    the HTML (HTML-only emails: LinkedIn alerts, platforms, Zendesk...). The
    raw HTML, often huge (templates, CSS), is returned only on request.

    Args:
        account: Account configuration.
        uid: IMAP UID of the message (string, specific to a folder and a UIDVALIDITY).
        folder: Folder containing the message (default INBOX).
        include_html: If True, adds the raw HTML in `html`.
        max_chars: Truncates `text` (and `html`) to this number of characters;
            `truncated` then tells whether anything was cut.

    Returns:
        Dict with {uid, message_id, in_reply_to, references, reply_to, date,
        from, to, cc, subject, flags, text, text_source, attachments}, plus
        `html` if requested, and `calendar` if the email carries an invitation
        (see `calendar_events`). `text_source` is "plain", "html" or "none". `message_id`,
        `in_reply_to` and `references` are the raw threading headers
        (angle brackets included), to pass back as is to save_draft to reply
        in the thread. Returns `{"error": "..."}` if the UID is not found.
    """
    with open_mailbox(account, folder=folder) as mb:
        msgs = list(mb.fetch(AND(uid=uid), limit=1, mark_seen=False))
        if not msgs:
            return {"error": f"UID {uid} not found in {folder}"}
        msg = msgs[0]
        if msg.text and msg.text.strip():
            text, source = msg.text, "plain"
        elif msg.html:
            text, source = html_to_text(msg.html), "html"
        else:
            text, source = "", "none"
        html = msg.html if include_html else None
        truncated = False
        if max_chars is not None:
            if len(text) > max_chars:
                text, truncated = text[:max_chars], True
            if html is not None and len(html) > max_chars:
                html, truncated = html[:max_chars], True
        result = {
            "uid": msg.uid,
            "message_id": _header(msg, "Message-ID"),
            "in_reply_to": _header(msg, "In-Reply-To"),
            "references": _header(msg, "References"),
            "reply_to": list(msg.reply_to),
            "date": msg.date.isoformat() if msg.date else None,
            "from": msg.from_,
            "to": list(msg.to),
            "cc": list(msg.cc),
            "subject": msg.subject,
            "flags": list(msg.flags),
            "text": text,
            "text_source": source,
            "attachments": [
                {"filename": a.filename, "content_type": a.content_type, "size": a.size}
                for a in msg.attachments
            ],
        }
        events = calendar_events(msg.obj)
        if events:
            result["calendar"] = events
        if include_html:
            result["html"] = html
        if max_chars is not None:
            result["truncated"] = truncated
        return result


class _TextExtractor(HTMLParser):
    """Collect the readable text of an email HTML (skips style, script, head)."""

    _SKIP = {"style", "script", "head", "title"}
    _BREAK = {"br", "p", "div", "tr", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(html: str | None) -> str:
    """Convert the HTML of an email into compact plain text.

    Removes style, script, head and comments (Outlook conditionals
    included), breaks lines on blocks, collapses whitespace (non-breaking
    spaces included) and drops empty lines.

    Args:
        html: The HTML of the message, or None.

    Returns:
        The extracted text, or "" if `html` is empty.
    """
    if not html:
        return ""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


# Outlook and Teams use Windows time zone names, not IANA ones.
_WINDOWS_TZ = {
    "Romance Standard Time": "Europe/Paris",
    "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest",
    "Central European Standard Time": "Europe/Warsaw",
    "GMT Standard Time": "Europe/London",
    "Greenwich Standard Time": "Atlantic/Reykjavik",
    "E. Europe Standard Time": "Europe/Chisinau",
    "FLE Standard Time": "Europe/Kiev",
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "Pacific Standard Time": "America/Los_Angeles",
    "India Standard Time": "Asia/Kolkata",
    "UTC": "UTC",
}

_ICS_TYPES = {"text/calendar", "application/ics"}


def _ics_lines(raw: str) -> Iterator[tuple[str, dict[str, str], str]]:
    """Split an iCalendar into (name, parameters, value) triples.

    Joins folded lines back (RFC 5545: a continuation starts with a space
    or a tab) and splits on the first ":" outside quotes, since parameters
    may contain one (CN="Doe: John").
    """
    unfolded: list[str] = []
    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and unfolded:
            unfolded[-1] += line[1:]
        elif line:
            unfolded.append(line)
    for line in unfolded:
        quoted = False
        for i, ch in enumerate(line):
            if ch == '"':
                quoted = not quoted
            elif ch == ":" and not quoted:
                break
        else:
            continue
        head, value = line[:i], line[i + 1 :]
        name, *raw_params = head.split(";")
        params: dict[str, str] = {}
        for item in raw_params:
            key, _, val = item.partition("=")
            params[key.upper()] = val.strip('"')
        yield name.upper(), params, value


def _ics_text(value: str) -> str:
    """Remove the escapes of an iCalendar TEXT value."""
    out, i = [], 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append("\n" if nxt in "nN" else nxt)
            i += 2
        else:
            out.append(value[i])
            i += 1
    return "".join(out).strip()


def _ics_datetime(params: dict[str, str], value: str) -> dict:
    """Convert a DTSTART/DTEND to ISO 8601, in the time zone of the machine.

    Returns:
        {"iso": ...}, with `all_day` for a date without time. If the TZID is
        unknown, the time is returned as is (naive) with `tzid` next to it,
        rather than shifted at random.
    """
    value = value.strip()
    if params.get("VALUE") == "DATE" or len(value) == 8:
        return {"iso": datetime.strptime(value[:8], "%Y%m%d").date().isoformat(), "all_day": True}
    naive = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return {"iso": naive.replace(tzinfo=timezone.utc).astimezone().isoformat()}
    tzid = params.get("TZID")
    if not tzid:
        return {"iso": naive.isoformat()}
    try:
        zone = ZoneInfo(_WINDOWS_TZ.get(tzid, tzid))
    except (ZoneInfoNotFoundError, ValueError):
        return {"iso": naive.isoformat(), "tzid": tzid}
    return {"iso": naive.replace(tzinfo=zone).astimezone().isoformat()}


def _ics_person(params: dict[str, str], value: str) -> dict:
    """Format an ORGANIZER or an ATTENDEE."""
    person = {"email": value.split(":", 1)[-1].strip() if value.lower().startswith("mailto:") else value}
    if params.get("CN"):
        person["name"] = params["CN"]
    if params.get("PARTSTAT"):
        person["partstat"] = params["PARTSTAT"]
    return person


def parse_ics(raw: str) -> list[dict]:
    """Extract the events of an iCalendar.

    Args:
        raw: The text content of the .ics file.

    Returns:
        List of dicts {method, uid, summary, start, end, location, organizer,
        attendees, status, rrule}; only the keys with a value are present.
        `start` and `end` are ISO 8601 (see `_ics_datetime`), `method` is
        REQUEST for an invitation, CANCEL for a cancellation, REPLY for an
        answer.
    """
    events: list[dict] = []
    method: str | None = None
    stack: list[str] = []
    event: dict | None = None
    for name, params, value in _ics_lines(raw):
        if name == "BEGIN":
            stack.append(value.upper())
            if value.upper() == "VEVENT":
                event = {"attendees": []}
            continue
        if name == "END":
            if stack:
                stack.pop()
            if value.upper() == "VEVENT" and event is not None:
                if method:
                    event = {"method": method, **event}
                if not event["attendees"]:
                    del event["attendees"]
                events.append(event)
                event = None
            continue
        if name == "METHOD" and stack == ["VCALENDAR"]:
            method = value.strip().upper()
            # METHOD may come after an already closed VEVENT: apply it back.
            for done in events:
                done.setdefault("method", method)
            continue
        # Properties of sub-blocks (VALARM) do not describe the event.
        if event is None or stack[-1:] != ["VEVENT"]:
            continue
        try:
            if name in ("DTSTART", "DTEND"):
                when = _ics_datetime(params, value)
                key = "start" if name == "DTSTART" else "end"
                event[key] = when["iso"]
                if when.get("all_day"):
                    event["all_day"] = True
                if when.get("tzid"):
                    event["tzid"] = when["tzid"]
            elif name in ("SUMMARY", "LOCATION"):
                if _ics_text(value):
                    event[name.lower()] = _ics_text(value)
            elif name in ("UID", "STATUS", "RRULE"):
                event[name.lower()] = value.strip()
            elif name == "ORGANIZER":
                event["organizer"] = _ics_person(params, value)
            elif name == "ATTENDEE":
                event["attendees"].append(_ics_person(params, value))
        except ValueError:
            # An unreadable date must not lose the rest of the invitation.
            event[name.lower() + "_raw"] = value
    return events


def calendar_events(message) -> list[dict]:
    """Extract the calendar invitations of a message.

    Outlook and Teams invitations come in a text/calendar part with no file
    name and no Content-Disposition: imap-tools puts it neither in the text
    nor in the attachments, hence this walk over the raw MIME.

    Args:
        message: The `email.message.Message` (`MailMessage.obj`).

    Returns:
        The events found (see `parse_ics`), without duplicates when the same
        invitation is both inline and attached.
    """
    events: list[dict] = []
    seen: set[tuple] = set()
    for part in message.walk():
        filename = (part.get_filename() or "").lower()
        if part.get_content_type() not in _ICS_TYPES and not filename.endswith(".ics"):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            raw = payload.decode(charset, errors="replace")
        except LookupError:
            raw = payload.decode("utf-8", errors="replace")
        for event in parse_ics(raw):
            key = (event.get("uid"), event.get("method"), event.get("start"))
            if key not in seen:
                seen.add(key)
                events.append(event)
    return events


def permanent_delete_emails(
    account: AccountConfig, uids: list[str], folder: str
) -> dict:
    """PERMANENTLY delete a list of UIDs from a folder (DELETE + EXPUNGE).

    Irreversible on the server: the messages do not go to the trash, they
    are erased.

    Safeguard: the folder must carry the `\\Trash` flag on the server (IMAP
    SPECIAL-USE attribute). Any other folder is refused, to prevent a
    destructive delete outside a trash folder.

    Args:
        account: Account configuration.
        uids: List of UIDs to erase.
        folder: Source folder (must be the trash).

    Returns:
        Dict {deleted: n, folder, uids}.

    Raises:
        ValueError: If the folder does not carry the \\Trash flag.
    """
    if not uids:
        return {"deleted": 0, "folder": folder, "uids": []}
    with open_mailbox(account) as mb:
        trash_folders = [f.name for f in mb.folder.list() if "\\Trash" in f.flags]
        if folder not in trash_folders:
            raise ValueError(
                f"'{folder}' is not a Trash folder (SPECIAL-USE flag \\Trash). "
                f"Allowed Trash folders: {trash_folders}"
            )
        mb.folder.set(folder)
        mb.delete(uids)
    return {"deleted": len(uids), "folder": folder, "uids": uids}


def create_folder(account: AccountConfig, folder: str) -> dict:
    """Create a new IMAP folder on the server.

    The name must follow the server hierarchy (e.g. 'INBOX.projects' for a
    subfolder of INBOX when the delimiter is '.').

    Args:
        account: Account configuration.
        folder: Full name of the folder to create.

    Returns:
        Dict {created: True, folder}.

    Raises:
        Exception: If the folder already exists or the name is invalid.
    """
    with open_mailbox(account) as mb:
        mb.folder.create(folder)
    return {"created": True, "folder": folder}


def move_emails(
    account: AccountConfig,
    uids: list[str],
    dest_folder: str,
    source_folder: str = "INBOX",
) -> dict:
    """Move a list of UIDs from a source folder to a destination folder.

    Reversible: the messages stay on the server, only in another folder.
    For a "delete", use dest_folder="Trash" (or the trash name of the server).

    Args:
        account: Account configuration.
        uids: List of IMAP UIDs to move (strings).
        dest_folder: Destination folder (must exist on the server).
        source_folder: Source folder (default INBOX).

    Returns:
        Dict {moved: n, source, dest, uids} with the number of moved messages.
    """
    if not uids:
        return {"moved": 0, "source": source_folder, "dest": dest_folder, "uids": []}
    with open_mailbox(account, folder=source_folder) as mb:
        mb.move(uids, dest_folder)
    return {
        "moved": len(uids),
        "source": source_folder,
        "dest": dest_folder,
        "uids": uids,
    }


def delete_folder(account: AccountConfig, folder: str) -> dict:
    """Delete an IMAP folder from the server. Destructive, not reversible.

    Safeguards:
      - Refuses to delete INBOX.
      - Refuses if the folder holds messages.
      - Refuses if the folder has subfolders.

    To delete a non-empty folder, first move its content (move_emails) and
    its subfolders elsewhere.

    Args:
        account: Account configuration.
        folder: Name of the folder to delete.

    Returns:
        Dict {deleted: True, folder} on success.

    Raises:
        ValueError: If INBOX, or if the folder holds messages/subfolders.
    """
    if folder.upper() == "INBOX":
        raise ValueError("Deleting INBOX is not allowed")
    with open_mailbox(account) as mb:
        mb.folder.set(folder)
        message_count = len(list(mb.uids(AND(all=True))))
        if message_count > 0:
            raise ValueError(
                f"Folder '{folder}' is not empty: {message_count} message(s). "
                f"Move them first with move_emails."
            )
        all_folders = list(mb.folder.list())
        delim = next((f.delim for f in all_folders if f.name == folder), ".")
        prefix = f"{folder}{delim}"
        children = [f.name for f in all_folders if f.name.startswith(prefix)]
        if children:
            raise ValueError(
                f"Folder '{folder}' has {len(children)} subfolder(s): "
                f"{', '.join(children[:5])}"
                f"{' ...' if len(children) > 5 else ''}. Move them first."
            )
        mb.folder.delete(folder)
    return {"deleted": True, "folder": folder}


def download_attachments(
    account: AccountConfig,
    uid: str,
    save_dir: str,
    folder: str = "INBOX",
) -> dict:
    """Download every attachment of an email to a local directory.

    Args:
        account: Account configuration.
        uid: IMAP UID of the message.
        save_dir: Destination directory (created if missing).
        folder: IMAP folder containing the message (default INBOX).

    Returns:
        Dict {uid, saved: [{filename, path, size}], skipped: []}.
    """
    from pathlib import Path

    dest = Path(save_dir).expanduser()
    dest.mkdir(parents=True, exist_ok=True)

    with open_mailbox(account, folder=folder) as mb:
        msgs = list(mb.fetch(AND(uid=uid), limit=1, mark_seen=False))
        if not msgs:
            return {"error": f"UID {uid} not found in {folder}"}
        msg = msgs[0]
        saved = []
        for a in msg.attachments:
            safe_name = "".join(
                c if c.isalnum() or c in " ._-()[]" else "_" for c in a.filename
            ) or f"attachment_{a.content_type.replace('/', '_')}"
            path = dest / safe_name
            path.write_bytes(a.payload)
            saved.append(
                {"filename": a.filename, "path": str(path), "size": a.size}
            )
    return {"uid": uid, "saved": saved}


def draft_bytes(msg) -> bytes:
    """The draft as bytes, with unfolded headers.

    With the default policy, Python folds a header longer than 78
    characters by encoding it in RFC 2047: an Outlook In-Reply-To (a very
    long identifier) becomes "=?utf-8?q?=3CPAYP...?=" and no longer joins
    its thread, and a long subject loses a space when folded.
    998 is the maximum line length allowed by RFC 5322.
    """
    return msg.as_bytes(policy=msg.policy.clone(max_line_length=998))


def save_draft(
    account: AccountConfig,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None = None,
    bcc: list[str] | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
    html_body: str | None = None,
    attachments: list[str] | None = None,
    drafts_folder: str = "Drafts",
) -> dict:
    """Create a draft in the Drafts folder through IMAP APPEND.

    Builds a UTF-8 RFC 822 message. If html_body is given, the email is
    multipart/alternative (text + html). If attachments are given, the email
    is multipart/mixed wrapping the body and each attachment.

    Args:
        account: Account configuration (from = account.username).
        to: List of recipients.
        subject: Subject.
        body: Plain text body (text/plain version).
        cc: Carbon copy recipients (optional).
        bcc: Blind carbon copy recipients (optional).
        in_reply_to: Message-ID of the email being answered (for threading).
            Normalized before writing: HTML entities unescaped, missing
            angle brackets added back.
        references: References string (for threading), same normalization.
        html_body: Optional HTML body (added as an alternative).
        attachments: List of local file paths to attach.
        drafts_folder: Drafts folder (default "Drafts").

    Returns:
        Dict {saved, folder, message_id, attachments}.

    Raises:
        FileNotFoundError: If an attachment path is not found.
    """
    import mimetypes
    from email.message import EmailMessage
    from email.utils import make_msgid, formatdate
    from pathlib import Path

    msg = EmailMessage()
    msg["From"] = account.username
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    new_message_id = make_msgid(domain=account.username.split("@")[-1])
    msg["Message-ID"] = new_message_id
    in_reply_to = _normalize_msgids(in_reply_to)
    references = _normalize_msgids(references)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references or in_reply_to
    elif references:
        msg["References"] = references

    msg.set_content(body, subtype="plain", charset="utf-8")
    if html_body:
        msg.add_alternative(html_body, subtype="html", charset="utf-8")

    attached_names: list[str] = []
    for path_str in attachments or []:
        path = Path(path_str).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Attachment not found: {path}")
        ctype, encoding = mimetypes.guess_type(str(path))
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        maintype, subtype_ = ctype.split("/", 1)
        data = path.read_bytes()
        msg.add_attachment(data, maintype=maintype, subtype=subtype_, filename=path.name)
        attached_names.append(path.name)

    raw = draft_bytes(msg)

    with open_mailbox(account) as mb:
        mb.client.append(drafts_folder, "\\Draft \\Seen", None, raw)

    return {
        "saved": True,
        "folder": drafts_folder,
        "message_id": new_message_id,
        "in_reply_to": msg["In-Reply-To"],
        "references": msg["References"],
        "attachments": attached_names,
    }


def _normalize_msgids(value: str | None) -> str | None:
    """Normalize a threading header (In-Reply-To / References).

    Repairs common caller-side distortions before writing the header, where
    a malformed Message-ID silently breaks the threading:
      - unescapes HTML entities (`&lt;id@h&gt;` -> `<id@h>`);
      - unfolds line breaks and collapses repeated spaces;
      - adds back missing angle brackets around each identifier;
      - drops leftover CR/LF (header injection).

    Args:
        value: One or more Message-IDs separated by spaces, or None.

    Returns:
        The normalized string (identifiers in angle brackets, separated by
        a space), or None if `value` is empty.

    Raises:
        ValueError: If an identifier holds an inner angle bracket (the
            header cannot be rebuilt without ambiguity).
    """
    import html as _html

    if not value:
        return None
    text = " ".join(_html.unescape(value).split())
    if not text:
        return None
    # Split on closing angle brackets to keep ids grouped, then fall back
    # to a space split for bare ids (without angle brackets).
    tokens: list[str] = []
    for chunk in text.replace(">", "> ").split():
        tok = chunk.strip().strip(",")
        if tok:
            tokens.append(tok)
    out: list[str] = []
    for tok in tokens:
        core = tok[1:] if tok.startswith("<") else tok
        core = core[:-1] if core.endswith(">") else core
        if "<" in core or ">" in core:
            raise ValueError(f"Malformed Message-ID: {tok!r}")
        out.append(f"<{core}>")
    return " ".join(out)


def _parse_imap_sexpr(s: bytes, pos: int = 0) -> tuple[object, int]:
    """Parse an IMAP S-expression from `s` starting at `pos`.

    Handles atoms (NIL, number, word), quoted strings (with \\ escapes),
    literals {n}\\r\\n... and parenthesized lists. Returns (value, pos_after).
    """
    while pos < len(s) and s[pos:pos + 1] in (b" ", b"\t", b"\r", b"\n"):
        pos += 1
    if pos >= len(s):
        return None, pos
    c = s[pos:pos + 1]
    if c == b"(":
        items: list = []
        pos += 1
        while True:
            while pos < len(s) and s[pos:pos + 1] in (b" ", b"\t", b"\r", b"\n"):
                pos += 1
            if pos >= len(s) or s[pos:pos + 1] == b")":
                pos += 1
                return items, pos
            item, pos = _parse_imap_sexpr(s, pos)
            items.append(item)
    if c == b'"':
        pos += 1
        out = bytearray()
        while pos < len(s):
            ch = s[pos:pos + 1]
            if ch == b"\\":
                out.append(s[pos + 1])
                pos += 2
            elif ch == b'"':
                pos += 1
                return out.decode("utf-8", errors="replace"), pos
            else:
                out.append(s[pos])
                pos += 1
        raise ValueError("Unterminated quoted string")
    if c == b"{":
        end = s.index(b"}", pos)
        n = int(s[pos + 1:end])
        start = end + 1
        if s[start:start + 2] == b"\r\n":
            start += 2
        value = s[start:start + n].decode("utf-8", errors="replace")
        return value, start + n
    start = pos
    while pos < len(s) and s[pos:pos + 1] not in (b" ", b"\t", b"\r", b"\n", b"(", b")"):
        pos += 1
    atom = s[start:pos].decode("utf-8", errors="replace")
    if atom.upper() == "NIL":
        return None, pos
    try:
        return int(atom), pos
    except ValueError:
        return atom, pos


def _walk_bodystructure(node) -> Iterator[dict]:
    """Walk a parsed BODYSTRUCTURE recursively and yield the leaf parts.

    For each leaf MIME part, yields a dict {content_type, filename, size,
    encoding}. filename comes from Content-Disposition (filename=) or else
    from Content-Type (name=).
    """
    if not isinstance(node, list) or not node:
        return
    if isinstance(node[0], list):
        for sub in node:
            if isinstance(sub, list):
                yield from _walk_bodystructure(sub)
            else:
                break
        return
    if len(node) < 7:
        return
    type_ = (node[0] or "").lower() if isinstance(node[0], str) else ""
    subtype = (node[1] or "").lower() if isinstance(node[1], str) else ""
    params = node[2]
    encoding = node[5] if isinstance(node[5], str) else None
    size = node[6] if isinstance(node[6], int) else None
    disposition = None
    for elt in node[7:]:
        if (
            isinstance(elt, list)
            and elt
            and isinstance(elt[0], str)
            and elt[0].lower() in ("attachment", "inline")
        ):
            disposition = elt
            break
    filename = None
    if disposition and len(disposition) >= 2 and isinstance(disposition[1], list):
        attrs = disposition[1]
        for j in range(0, len(attrs) - 1, 2):
            if isinstance(attrs[j], str) and attrs[j].lower() == "filename":
                filename = attrs[j + 1]
                break
    if filename is None and isinstance(params, list):
        for j in range(0, len(params) - 1, 2):
            if isinstance(params[j], str) and params[j].lower() == "name":
                filename = params[j + 1]
                break
    yield {
        "content_type": f"{type_}/{subtype}",
        "filename": filename,
        "size": size,
        "encoding": encoding,
    }


def attachments_meta(
    account: AccountConfig, uids: list[str], folder: str = "INBOX"
) -> dict[str, list[dict]]:
    """Fetch the attachment metadata for a list of UIDs.

    Uses a raw UID FETCH BODYSTRUCTURE (no body download). Returns, for each
    UID, the list of leaf MIME parts with their content_type, optional
    filename, size and encoding.

    Args:
        account: Account configuration.
        uids: List of UIDs to inspect.
        folder: Source IMAP folder (default INBOX).

    Returns:
        Dict {uid: [{content_type, filename, size, encoding}, ...]}.
        UIDs not found are absent from the dict.
    """
    if not uids:
        return {}
    result: dict[str, list[dict]] = {}
    BATCH = 200
    with open_mailbox(account, folder=folder) as mb:
        for i in range(0, len(uids), BATCH):
            batch = uids[i:i + BATCH]
            uid_set = ",".join(batch)
            typ, data = mb.client.uid("FETCH", uid_set, "(BODYSTRUCTURE)")
            if typ != "OK":
                continue
            for line in data:
                if not isinstance(line, (bytes, bytearray)):
                    continue
                paren_start = bytes(line).find(b"(")
                if paren_start == -1:
                    continue
                inner, _ = _parse_imap_sexpr(bytes(line), paren_start)
                if not isinstance(inner, list):
                    continue
                uid_val = None
                bs = None
                j = 0
                while j < len(inner) - 1:
                    key = inner[j]
                    if isinstance(key, str):
                        ku = key.upper()
                        if ku == "UID":
                            uid_val = inner[j + 1]
                        elif ku == "BODYSTRUCTURE":
                            bs = inner[j + 1]
                    j += 2
                if uid_val is None or bs is None:
                    continue
                parts = list(_walk_bodystructure(bs))
                result[str(uid_val)] = parts
    return result


_FLAG_ALIASES = {
    "flagged": "\\Flagged",
    "seen": "\\Seen",
    "answered": "\\Answered",
    "draft": "\\Draft",
}


def _normalize_flag(flag: str) -> str:
    """Translate an alias (flagged, seen, answered, draft) into an IMAP system flag.

    A flag starting with a backslash is kept as is; any other name is an
    IMAP keyword (e.g. NonJunk, $Label1) passed through unchanged.

    Raises:
        ValueError: If the flag is empty, holds a space or a parenthesis, or
            is \\Deleted (deleting goes through move_emails or
            permanent_delete_emails, which have their safeguards).
    """
    f = flag.strip()
    f = _FLAG_ALIASES.get(f.lower(), f)
    if not f or any(c.isspace() or c in "()" for c in f):
        raise ValueError(f"Invalid flag: {flag!r}")
    if f.lower() == "\\deleted":
        raise ValueError(
            "\\Deleted is not allowed here: use move_emails (trash) "
            "or permanent_delete_emails"
        )
    return f


def set_flags(
    account: AccountConfig,
    uids: list[str],
    flags: list[str],
    value: bool,
    folder: str = "INBOX",
) -> dict:
    """Add or remove flags on a list of UIDs, then read their state back.

    Args:
        account: Account configuration.
        uids: IMAP UIDs to change.
        flags: Flags to set or clear. Aliases: flagged (follow-up), seen
            (read), answered, draft; otherwise a raw IMAP flag or keyword.
        value: True = add the flags, False = remove them.
        folder: Folder of the messages (default INBOX).

    Returns:
        Dict {folder, flags, value, messages: {uid: [flags after]}, missing}.
        `missing` lists the UIDs not found in the folder.

    Raises:
        ValueError: If a flag is invalid or is \\Deleted.
    """
    imap_flags = [_normalize_flag(f) for f in flags]
    result = {"folder": folder, "flags": imap_flags, "value": value, "messages": {}, "missing": []}
    if not uids or not imap_flags:
        result["missing"] = list(uids)
        return result
    with open_mailbox(account, folder=folder) as mb:
        existing = set(mb.uids(AND(uid=uids)))
        targets = [u for u in uids if u in existing]
        if targets:
            mb.flag(targets, imap_flags, value)
            result["messages"] = {
                m.uid: list(m.flags)
                for m in mb.fetch(AND(uid=targets), headers_only=True, mark_seen=False)
            }
    result["missing"] = [u for u in uids if u not in existing]
    return result


def unread_count(account: AccountConfig, folder: str = "INBOX") -> int:
    """Return the number of unread messages in a folder.

    Uses `mb.uids()` (downloads no body, only the list of UIDs).

    Args:
        account: Account configuration.
        folder: Folder to count (default INBOX).

    Returns:
        Number of messages without the \\Seen flag.
    """
    with open_mailbox(account, folder=folder) as mb:
        return len(list(mb.uids(AND(seen=False))))
