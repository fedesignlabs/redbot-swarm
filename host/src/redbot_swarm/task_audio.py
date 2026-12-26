import shutil
import subprocess
import threading


class TaskAnnouncementError(Exception):
    pass


class TaskAnnouncer:
    # Quoted because threading.Lock is a function, not a type, before Python 3.13.
    def __init__(self, speaker_lock: "threading.Lock | None" = None) -> None:
        self._speaker_lock = speaker_lock or threading.Lock()
        executable = shutil.which("espeak-ng")
        if executable is None:
            raise TaskAnnouncementError(
                "task announcements require espeak-ng; install it and configure "
                "the I2S speaker as the default ALSA output"
            )
        self._executable = executable

    def announce_started(self, task_type: str) -> None:
        task_name = task_type.replace("_", " ")
        message = f"Starting task: {task_name}"
        if not self._speaker_lock.acquire(blocking=False):
            raise TaskAnnouncementError("speaker is in use by live audio")
        try:
            subprocess.run(
                [self._executable, message],
                check=True,
                timeout=15,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            detail = getattr(exc, "stderr", None)
            suffix = f": {detail.strip()}" if detail and detail.strip() else ""
            raise TaskAnnouncementError(
                f"could not announce task {task_type!r}{suffix}"
            ) from exc
        finally:
            self._speaker_lock.release()
