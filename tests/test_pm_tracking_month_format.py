"""The current PM month must be YYYY-MM whatever the browser's en-CA layout is."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "assets" / "js" / "pm-tracking.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required")
def test_today_month_ignores_locale_layout():
    function = re.search(r"const todayMonth = .*?\n  };", SOURCE.read_text(encoding="utf-8"), re.S)
    assert function
    script = (
        "Intl.DateTimeFormat.prototype.__defineGetter__('format', () => () => '12/2026');\n"
        + function.group(0)
        + "\nprocess.stdout.write(todayMonth());"
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert re.fullmatch(r"\d{4}-\d{2}", result.stdout)