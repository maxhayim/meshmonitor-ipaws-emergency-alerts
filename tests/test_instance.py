"""--instance gives each timer its own data folder (settings, history, ledger)."""
import os

import pytest

from conftest import ipaws


def test_no_instance_keeps_the_default_folder(monkeypatch):
    monkeypatch.setattr(ipaws.sys, "argv", ["ipaws_emergency_alerts.py"])
    assert ipaws.data_dir_from_env({"IPAWS_DATA_DIR": "/data/x"}) == "/data/x"


@pytest.mark.parametrize("argv", [["--instance=meshtastic"], ["--instance", "meshtastic"]])
def test_instance_appends_the_name(monkeypatch, argv):
    monkeypatch.setattr(ipaws.sys, "argv", ["ipaws_emergency_alerts.py", *argv])
    assert ipaws.data_dir_from_env({"IPAWS_DATA_DIR": "/data/x/"}) == "/data/x_meshtastic"
    assert ipaws.data_dir_from_env({}) == os.path.join(ipaws.SCRIPT_DIR, "ipaws_data") + "_meshtastic"


@pytest.mark.parametrize("bad", ["../up", "a b", "", "x" * 33])
def test_bad_instance_is_refused(monkeypatch, bad):
    monkeypatch.setattr(ipaws.sys, "argv", ["ipaws_emergency_alerts.py", f"--instance={bad}"])
    with pytest.raises(SystemExit):
        ipaws.data_dir_from_env({})
