"""Notification of the system, shown by a process without a window. It is optional: a failure is only logged."""

from __future__ import annotations

import logging
import os
import subprocess
import sys

log = logging.getLogger(__name__)

TITLE = "Fakturácia"

_MACOS = """on run argv
display notification (item 2 of argv) with title (item 3 of argv) subtitle (item 1 of argv)
end run"""

# Texts come through the environment, so nothing has to be quoted. The notification is shown under PowerShell,
# an application without an installer has no identity of its own.
_WINDOWS = r"""
$ErrorActionPreference = 'Stop'
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$template = [Windows.UI.Notifications.ToastTemplateType]::ToastText02
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent($template)
$texts = $xml.GetElementsByTagName('text')
$null = $texts.Item(0).AppendChild($xml.CreateTextNode($env:NOTIFY_TITLE))
$null = $texts.Item(1).AppendChild($xml.CreateTextNode($env:NOTIFY_TEXT))
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def show(heading: str, text: str) -> None:
    env = None
    if sys.platform == "darwin":
        command = ["/usr/bin/osascript", "-e", _MACOS, heading, text, TITLE]
    elif sys.platform == "win32":
        command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS]
        env = {**os.environ, "NOTIFY_TITLE": f"{TITLE}: {heading}", "NOTIFY_TEXT": text}
    else:
        command = ["notify-send", "--app-name", TITLE, heading, text]
    try:
        subprocess.run(command, env=env, check=True, capture_output=True, timeout=30, stdin=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Oznámenie sa nepodarilo zobraziť: %s", exc)
