#!/usr/bin/env python3
"""Mac Mail.app - e.g. a school or work (Microsoft 365) email, and any other
account added in System Settings -> Internet Accounts. Goes through Apple
Mail rather than Microsoft's API because schools usually block third-party
Graph apps; Mail's own sign-in is allowed. Gmail stays on google_server.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import Halted, audit, guard_send, record_send, wrap_untrusted  # noqa: E402
from lib.macapps import run_app_script  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("mail")
SEP, REC = "\x1f", "\x1e"  # field / record separators that never appear in mail text


def _osa(script: str, *args: str, timeout: int = 120) -> str:
    # write=True: this also sends mail, which must never be retried after a mid-send drop
    proc = run_app_script("Mail", ["osascript", "-e", script, *args], timeout=timeout, write=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip())
    return proc.stdout.rstrip("\n")


_ACCOUNTS = """
tell application "Mail"
  set out to ""
  repeat with a in accounts
    set out to out & (name of a) & "\x1f" & ((email addresses of a) as string) & linefeed
  end repeat
  return out
end tell
"""


@mcp.tool()
def mail_accounts() -> str:
    """Accounts set up in Mac Mail (e.g. a school account)."""
    try:
        out = _osa(_ACCOUNTS)
    except Exception as exc:
        return f"FAILED: {exc}"
    rows = [l.split(SEP) for l in out.splitlines() if l.strip()]
    return "\n".join(f"{r[0]}: {r[1] if len(r) > 1 else ''}" for r in rows) or \
        "No accounts in Mail yet - add one in System Settings -> Internet Accounts."


_SEARCH = """
on run {acctName, boxName, dayCount, query, maxCount, unreadOnly}
  set cutoff to (current date) - (dayCount as integer) * days
  tell application "Mail"
    set out to ""
    set n to 0
    repeat with a in accounts
      if acctName is "" or name of a is acctName then
        try
          set mb to first mailbox of a whose name is boxName -- case-insensitive: Exchange says "Inbox", Gmail "INBOX"
        on error
          set mb to missing value
        end try
        if mb is not missing value then
          if unreadOnly is "true" then
            set msgs to (messages of mb whose date received > cutoff and read status is false)
          else
            set msgs to (messages of mb whose date received > cutoff)
          end if
          repeat with m in msgs
            set subj to subject of m
            set snd to sender of m
            if query is "" or subj contains query or snd contains query then
              set out to out & (id of m) & "\x1f" & (name of a) & "\x1f" & boxName & "\x1f" & ((date received of m) as string) & "\x1f" & snd & "\x1f" & subj & "\x1f" & (read status of m as string) & "\x1e"
              set n to n + 1
              if n >= (maxCount as integer) then return out
            end if
          end repeat
        end if
      end if
    end repeat
    return out
  end tell
end run
"""


@mcp.tool()
def mail_search(query: str = "", account: str = "", mailbox: str = "INBOX", days: int = 7,
                limit: int = 20, unread_only: bool = False) -> str:
    """Search Mac Mail (e.g. school email) by sender or subject text within the last N
    days. Empty query lists recent mail. account: name from mail_accounts
    (blank = all). Returns ids to use with mail_read / mail_reply."""
    try:
        out = _osa(_SEARCH, account, mailbox, str(days), query, str(limit), "true" if unread_only else "false")
    except Exception as exc:
        return f"FAILED: {exc}"
    rows = [r.split(SEP) for r in out.split(REC) if r.strip()]
    audit("mail_search", query=query, count=len(rows))
    if not rows:
        return f"No mail matching {query!r} in the last {days} days."
    lines = [f"[{r[0]} | {r[1]} | {r[2]}] {r[3]} | {r[4]} | {r[5]}{'' if r[6] == 'true' else ' (unread)'}"
             for r in rows if len(r) >= 7]
    return wrap_untrusted("\n".join(lines))


_READ = """
on run {acctName, boxName, msgId}
  tell application "Mail"
    set m to first message of (first mailbox of account acctName whose name is boxName) whose id is (msgId as integer)
    return (sender of m) & "\x1f" & (subject of m) & "\x1f" & ((date received of m) as string) & "\x1f" & (content of m)
  end tell
end run
"""


@mcp.tool()
def mail_read(message_id: str, account: str, mailbox: str = "INBOX") -> str:
    """Read one email in full (id, account and mailbox come from mail_search)."""
    try:
        f = _osa(_READ, account, mailbox, message_id).split(SEP, 3)
    except Exception as exc:
        return f"FAILED: {exc}"
    audit("mail_read", account=account, id=message_id)
    return wrap_untrusted(f"From: {f[0]}\nSubject: {f[1]}\nDate: {f[2]}\n\n{f[3][:20000]}")


_SEND = """
on run {acctName, toAddr, subj, body}
  tell application "Mail"
    set fromAddr to item 1 of (email addresses of account acctName)
    set msg to make new outgoing message with properties {sender:fromAddr, subject:subj, content:body, visible:false}
    tell msg to make new to recipient at end of to recipients with properties {address:toAddr}
    send msg
  end tell
end run
"""


@mcp.tool()
def mail_send(to: str, subject: str, body: str, account: str) -> str:
    """Send a new email from a Mac Mail account (e.g. a school address)."""
    try:
        guard_send("mail", to, f"{subject} :: {body}")
    except Halted as exc:
        return f"REFUSED: {exc}"
    try:
        _osa(_SEND, account, to, subject, body)
    except Exception as exc:
        return f"FAILED: {exc}"
    record_send("mail", to)
    return f"Sent from {account} to {to}."


_REPLY = """
on run {acctName, boxName, msgId, body}
  tell application "Mail"
    set m to first message of (first mailbox of account acctName whose name is boxName) whose id is (msgId as integer)
    set r to reply m opening window no
    set content of r to body & return & return & (content of r)
    send r
    return (sender of m)
  end tell
end run
"""


@mcp.tool()
def mail_reply(message_id: str, account: str, body: str, mailbox: str = "INBOX") -> str:
    """Reply in-thread to an email in Mac Mail (ids from mail_search)."""
    try:
        guard_send("mail", f"{account}:{message_id}", body)
    except Halted as exc:
        return f"REFUSED: {exc}"
    try:
        to = _osa(_REPLY, account, mailbox, message_id, body)
    except Exception as exc:
        return f"FAILED: {exc}"
    record_send("mail", to)
    return f"Replied to {to}."


if __name__ == "__main__":
    mcp.run()
