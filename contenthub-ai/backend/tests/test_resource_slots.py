import subprocess
import sys
from pathlib import Path

from app.services.monitoring.resource_slots import occupied_slots, resource_slot


def test_browser_slots_are_shared_with_other_processes(tmp_path: Path) -> None:
    script = (
        "from pathlib import Path;"
        "from app.services.monitoring.resource_slots import resource_slot;"
        f"slot = resource_slot(Path({str(tmp_path)!r}), 'playwright', 1);"
        "print(slot.__enter__());slot.__exit__(None,None,None)"
    )
    with resource_slot(tmp_path, "playwright", 1) as acquired:
        assert acquired
        assert occupied_slots(tmp_path, "playwright", 1) == 1
        assert subprocess.check_output([sys.executable, "-c", script], text=True).strip() == "False"
    assert occupied_slots(tmp_path, "playwright", 1) == 0
    assert subprocess.check_output([sys.executable, "-c", script], text=True).strip() == "True"
