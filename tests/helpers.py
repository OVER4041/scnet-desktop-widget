"""Shared test helpers (not a test module)."""
from pathlib import Path
import shutil


def bash_executable():
    """A Bash for running the generated remote scripts locally, or None to skip."""
    if Path("/bin/bash").is_file():
        return "/bin/bash"
    git = shutil.which("git")
    if git:
        candidate = Path(git).resolve().parent.parent / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None
