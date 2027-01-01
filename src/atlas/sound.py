"""Volume, mute, and play, pause or skip for whatever is playing."""

from __future__ import annotations

import ctypes
import subprocess
import time


_PLAYER = r"""$ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.Runtime.WindowsRuntime
$task = ([WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Get-Answer($op, $kind) { $t = $task.MakeGenericMethod($kind).Invoke($null, @($op)); [void]$t.Wait(3000); $t.Result }
$kind = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$all = Get-Answer ($kind::RequestAsync()) $kind
function Get-Players($on) { @($all.GetSessions() | Where-Object { ($do -eq 'pause' -or $_.SourceAppUserModelId -notmatch 'whatsapp|telegram') -and (-not $on -or $_.GetPlaybackInfo().PlaybackStatus -eq 'Playing') }) }
$do = '<do>'; $now = "$($all.GetCurrentSession().SourceAppUserModelId)"; $on = @(Get-Players $true); $it = @($on + @(Get-Players $false | Sort-Object { $_.SourceAppUserModelId -ne $now }))[0]
function Write-Title($p) { $i = Get-Answer $p.TryGetMediaPropertiesAsync() ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties, Windows.Media.Control, ContentType = WindowsRuntime]); $i.Title; $i.Artist }
[Console]::OutputEncoding = [Text.Encoding]::UTF8
if ($do -eq 'play' -and $on) { 'already'; Write-Title $on[0]; exit }
if (($do -eq 'pause' -and -not $on) -or ($do -ne 'look' -and -not $it)) { 'none'; exit }
if ($do -eq 'next') { if ($it.GetPlaybackInfo().Controls.IsNextEnabled -and (Get-Answer $it.TrySkipNextAsync() ([bool]))) { 'done'; Start-Sleep -Milliseconds 700; Write-Title $it } else { 'failed' }; exit }
if ($do -eq 'previous') { if ($it.GetPlaybackInfo().Controls.IsPreviousEnabled -and (Get-Answer $it.TrySkipPreviousAsync() ([bool]))) { 'done'; Start-Sleep -Milliseconds 700; Write-Title $it } else { 'failed' }; exit }
if ($do -eq 'play') { [void](Get-Answer $it.TryPlayAsync() ([bool])) }
if ($do -eq 'pause') { foreach ($p in $on) { [void](Get-Answer $p.TryPauseAsync() ([bool])) } }
foreach ($i in 1..20) { if ([bool]@(Get-Players $true) -eq ($do -ne 'pause')) { 'done'; if ($do -ne 'pause') { Write-Title @(Get-Players $true)[0] }; exit }; Start-Sleep -Milliseconds 200 }
'failed'"""


def _player(do: str) -> tuple[str, str]:
    """Ask Windows to play, pause, next or previous, and whether it happened ("look" only waits for something to play):
    done, already, none (no player is open) or failed, and what is playing. A voice message in a chat app is never what "play" means.

    shortcut: PowerShell needs a second to start; use a WinRT package if that gets annoying."""
    try:
        got = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PLAYER.replace("<do>", do)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, creationflags=subprocess.CREATE_NO_WINDOW).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        got = []
    return (got or ["failed"])[0].strip("\ufeff "), " by ".join(x.strip() for x in got[1:3] if x.strip())


def _sounds() -> bool:
    """Does the PC make a sound right now? For players Windows doesn't know, such as VLC."""
    meter, end = loudness(), time.time() + 0.6
    while time.time() < end:
        if meter() > 0.005:
            return True
        time.sleep(0.05)
    return False


def _press_media(vk: int) -> None:
    ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
    ctypes.windll.user32.keybd_event(vk, 0, 2, 0)


def _play(action: str) -> str:
    """Play, pause, next or previous: only what was asked for, and only "done" when it was."""
    from atlas import tools

    from atlas import apps

    got, title = _player(action)
    if got == "already":
        return f"{title or 'It'} is already playing."
    if got == "none" and action == "play":
        if not (h := next(iter(apps.windows_of("spotify")), 0)):
            return "There's nothing open to play. Tell me which song."
        for _ in range(2):  # a Spotify that was only just opened may miss the first one
            ctypes.windll.user32.PostMessageW(h, 0x319, h, 14 << 16)  # play, to Spotify itself: the key would go to any player
            got, title = _player("look")
            if got == "done":
                break
    elif got == "none" and _sounds():
        _press_media(_KEYS[action])
        time.sleep(0.8)
        got = "done" if action != "pause" or not _sounds() else "failed"
    elif got == "none":
        return "Nothing is playing."
    if got == "done":
        tools.back.append(("All right.", lambda: _play({"play": "pause", "pause": "play", "next": "previous", "previous": "next"}[action])))
        return "Paused." if action == "pause" else f"Playing {title}." if title else "Playing."
    return {"play": "I couldn't get it to play.", "pause": "I couldn't pause it."}.get(action, "I couldn't skip it.")


_KEYS = {"pause": 0xB3, "next": 0xB0, "previous": 0xB1}
_VK = {
    "volume_up": 0xAF,
    "volume_down": 0xAE,
}


def _speakers(iid: str, *methods):
    """One of Windows' own interfaces to the speakers that are in use now."""
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, POINTER

    class Wanted(comtypes.IUnknown):
        _iid_ = GUID(iid)
        _methods_ = list(methods)

    class Speaker(comtypes.IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "what"), (["in"], ctypes.c_uint, "where"),
                               (["in"], ctypes.c_void_p, "how"), (["out"], POINTER(POINTER(Wanted)), "got"))]

    class Speakers(comtypes.IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [COMMETHOD([], HRESULT, "_0"),
                     COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], ctypes.c_uint, "flow"), (["in"], ctypes.c_uint, "role"),
                               (["out"], POINTER(POINTER(Speaker)), "got"))]

    comtypes.CoInitialize()
    all_ = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=Speakers)
    return all_.GetDefaultAudioEndpoint(0, 1).Activate(ctypes.byref(Wanted._iid_), 23, None)


def pc_sound(on: bool) -> None:
    """The PC's sound on or off. Not the mute key: that only flips it, so "unmute" could mute."""
    from comtypes import COMMETHOD, HRESULT

    _speakers("{5CDF2C82-841E-4546-9722-0CF74078229A}", *(COMMETHOD([], HRESULT, f"_{i}") for i in range(11)),  # IAudioEndpointVolume
              COMMETHOD([], HRESULT, "SetMute", (["in"], ctypes.c_int, "off"), (["in"], ctypes.c_void_p, "by"))).SetMute(not on, None)


def volume(percent: int | None = None) -> int:
    """How loud the PC is set, after setting it when a number is given."""
    from comtypes import COMMETHOD, HRESULT, POINTER

    v = _speakers("{5CDF2C82-841E-4546-9722-0CF74078229A}", *(COMMETHOD([], HRESULT, f"_{i}") for i in range(4)),
                  COMMETHOD([], HRESULT, "SetLevel", (["in"], ctypes.c_float, "to"), (["in"], ctypes.c_void_p, "by")), COMMETHOD([], HRESULT, "_5"),
                  COMMETHOD([], HRESULT, "GetLevel", (["out"], POINTER(ctypes.c_float), "is")))
    if percent is not None:
        v.SetLevel(percent / 100, None)
        if percent:
            pc_sound(True)
    return round(v.GetLevel() * 100)


def hush():
    """Turn the PC's sound down while he listens. Returns what puts it back, unless someone changed the volume meanwhile.

    shortcut: if ATLAS crashes within those few seconds the sound stays low, so keep the time short."""
    from comtypes import COMMETHOD, HRESULT, POINTER

    v = _speakers("{5CDF2C82-841E-4546-9722-0CF74078229A}", *(COMMETHOD([], HRESULT, f"_{i}") for i in range(4)),
                  COMMETHOD([], HRESULT, "SetLevel", (["in"], ctypes.c_float, "to"), (["in"], ctypes.c_void_p, "by")), COMMETHOD([], HRESULT, "_5"),
                  COMMETHOD([], HRESULT, "GetLevel", (["out"], POINTER(ctypes.c_float), "is")))
    was = v.GetLevel()
    v.SetLevel(low := was / 5, None)
    return lambda: v.SetLevel(was, None) if abs(v.GetLevel() - low) < 0.02 else None


def loudness():
    """A function that tells how loud the PC is right now, from 0 to 1. Use it in the thread that asked for it."""
    from comtypes import COMMETHOD, HRESULT, POINTER

    return _speakers("{C02216F6-8C67-4B5B-9D00-D008E73E0064}", COMMETHOD([], HRESULT, "GetPeakValue", (["out"], POINTER(ctypes.c_float), "v"))).GetPeakValue  # IAudioMeterInformation


def media(action: str, steps: int = 5) -> str:
    from atlas import tools

    action = {"resume": "play", "stop": "pause"}.get(action, action)
    if action in ("play", *_KEYS):
        return _play(action)
    if action in ("mute", "unmute"):
        pc_sound(action == "unmute")
        tools.back.append(("All right.", lambda: pc_sound(action != "unmute")))
        return "The sound is on." if action == "unmute" else "Muted."
    vk = _VK.get(action)
    if vk is None:
        return f"Unknown action {action}. Use one of play, {', '.join([*_KEYS, *_VK])}, mute, unmute."
    was = volume()
    for _ in range(max(1, min(int(steps), 50))):  # one press is 2%
        _press_media(vk)
    tools.back.append((f"Volume back at {was} percent.", lambda: volume(was)))
    return f"Volume {volume()} percent."
