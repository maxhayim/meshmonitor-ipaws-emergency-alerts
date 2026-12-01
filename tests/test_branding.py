"""Branding, version and documentation consistency across the repository."""

import os
import re
import struct

import pytest

from conftest import ROOT, ipaws

TEXT_EXT = (".py", ".md", ".txt", ".example", ".yml", ".yaml", ".svg")
REPO = "github.com/maxhayim/meshmonitor-ipaws-emergency-alerts"
VERSION = "1.0.0"


def repo_files():
    out = []
    for dirpath, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", ".venv", "ipaws_data", "__pycache__", ".pytest_cache",
                                                "dist", ".prismor")]
        for f in files:
            if f.endswith(TEXT_EXT) or f in (".gitignore", ".env.example", "LICENSE"):
                out.append(os.path.join(dirpath, f))
    return out


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def test_version_constants_agree():
    head = read("ipaws_emergency_alerts.py").encode("utf-8")[:1024].decode("utf-8", "ignore")
    assert "# mm_meta:" in head  # MeshMonitor reads mm_meta from the first 1KB
    for line in ("#   name: IPAWS Emergency Alerts", "#   emoji: 🚨", "#   language: Python",
                 f"#   version: {VERSION}", "#   author: maxhayim",
                 "#   source: maxhayim/meshmonitor-ipaws-emergency-alerts/ipaws_emergency_alerts.py"):
        assert line in head, line
    assert ipaws.IPAWS_VERSION == f"v{VERSION}"
    assert f"IPAWS Emergency Alerts — v{VERSION}" in head
    assert f"## [v{VERSION}]" in read("CHANGELOG.md")
    assert f"Release-v{VERSION}-orange" in read("README.md")
    assert f"IPAWS Emergency Alerts v{VERSION}" in read(".env.example")
    notes = read(f"docs/releases/v{VERSION}.md")
    assert notes.startswith(f"# 🚨 📡 IPAWS Emergency Alerts — v{VERSION}\n")
    assert f"**Tag:** `v{VERSION}`" in notes


def test_release_workflow_matches_assets():
    wf = read(".github/workflows/release.yml")
    assert "--draft" in wf and "--prerelease" in wf and "pytest" in wf
    for asset in ("cp ipaws_emergency_alerts.py dist/", "meshmonitor-ipaws-emergency-alerts-${TAG}.zip",
                  "ipaws-emergency-alerts-icons-${TAG}.zip", "SHA256SUMS.txt"):
        assert asset in wf, asset
    assert 'grep -q "^IPAWS_VERSION = ' in wf
    assert re.search(r"^\*\*[^*:]+(: [^*]+)?\*\*$", read(f"docs/releases/v{VERSION}.md"), re.M)


def test_no_pages_site():
    wfs = os.listdir(os.path.join(ROOT, ".github", "workflows"))
    assert sorted(wfs) == ["release.yml", "tests.yml"]
    for name in ("mkdocs.yml", "_config.yml", "CNAME", "docs/index.html", "docs/_config.yml"):
        assert not os.path.exists(os.path.join(ROOT, name)), name


def test_script_starts_with_shebang_and_is_stdlib_only():
    src = read("ipaws_emergency_alerts.py")
    assert src.startswith("#!/usr/bin/env python3\n")
    imports = set(re.findall(r"^\s*(?:from|import)\s+([A-Za-z_][\w]*)", src, re.M))
    stdlib = {"__future__", "argparse", "base64", "hashlib", "hmac", "html", "json", "os", "re", "secrets", "sys",
              "tempfile", "time", "urllib", "xml", "dataclasses", "datetime", "typing", "zoneinfo", "backports",
              "fcntl", "http", "threading"}
    assert imports <= stdlib, imports - stdlib


@pytest.mark.parametrize("name,size", [("logo.png", 2048), ("icon-512.png", 512), ("icon-192.png", 192)])
def test_png_assets_exist_with_expected_size(name, size):
    with open(os.path.join(ROOT, "docs", "assets", name), "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", head[16:24])
    assert (w, h) == (size, size)


def test_svg_master_and_favicon():
    svg = read("docs/assets/logo.svg")
    assert svg.startswith("<svg") and 'viewBox="0 0 1024 1024"' in svg
    assert '<title id="title">MeshMonitor IPAWS Emergency Alerts Logo</title>' in svg
    assert '<rect x="16" y="16" width="992" height="992" rx="220"/>' in svg   # same tile as the NAS icon
    assert "<image" not in svg and 'href="http' not in svg
    with open(os.path.join(ROOT, "docs", "assets", "favicon.ico"), "rb") as f:
        assert f.read(4) == b"\x00\x00\x01\x00"


def test_no_government_insignia_assets():
    for name in os.listdir(os.path.join(ROOT, "docs", "assets")):
        assert not re.search(r"fema|dhs|seal|insignia", name, re.I), name
    assert sorted(os.listdir(os.path.join(ROOT, "docs", "assets"))) == [
        "favicon.ico", "icon-192.png", "icon-512.png", "logo.png", "logo.svg"]


def test_readme_opening_and_badges():
    readme = read("README.md")
    assert readme.startswith('<p align="center">\n  <img src="docs/assets/logo.png"')
    assert 'width="200"' in readme.split("</p>")[0]
    assert "# 🚨 📡 IPAWS Emergency Alerts" in readme
    for badge in ("Python-3.8%2B", "License-MIT", f"{REPO}/releases", f"{REPO}/actions/workflows/tests.yml/badge.svg"):
        assert badge in readme
    assert "not affiliated with, endorsed by, or an official product of the Federal Emergency Management Agency" in readme
    assert "not a replacement for official emergency alerting systems" in readme


REQUIRED_SECTIONS = [
    "Project Overview", "How It Works", "Quick Start", "Features", "Supported Data Sources", "Operating Modes",
    "Requirements", "Configuration", "MeshMonitor Integration", "Commands and Automatic Alerts",
    "Safety and Reliability", "Remote Access", "Known Limitations", "Testing", "License", "Contributing",
    "Related Projects", "Acknowledgments",
]


def test_readme_sections_in_order():
    headings = re.findall(r"^## (.+)$", read("README.md"), re.M)
    positions = []
    for sec in REQUIRED_SECTIONS:
        idx = next((i for i, h in enumerate(headings) if sec in h), None)
        assert idx is not None, f"missing section {sec}"
        positions.append(idx)
    assert positions == sorted(positions), headings


def test_required_files_exist():
    for p in ("README.md", "CHANGELOG.md", "LICENSE", "SECURITY.md", "CONTRIBUTING.md", "CODE_OF_CONDUCT.md",
              ".env.example", "requirements-dev.txt", "docs/configuration.md", "docs/examples.md",
              "docs/meshmonitor.md", "docs/providers.md", f"docs/releases/v{VERSION}.md"):
        assert os.path.isfile(os.path.join(ROOT, p)), p


def test_install_urls_point_to_known_repos():
    allowed = {REPO, "github.com/maxhayim/meshmonitor-nationalairspacesystem-status"}
    for p in repo_files():
        with open(p, encoding="utf-8") as f:
            text = f.read()
        for url in re.findall(r"github\.com/maxhayim/[A-Za-z0-9._-]+", text):
            assert re.sub(r"\.git$", "", url.rstrip(".")) in allowed, (p, url)


@pytest.mark.parametrize("pattern", [r"\bNAS_", r"!nas\b", r"national_airspace_system_status\.py", r"nas_cache",
                                     r"nasstatus\.faa\.gov", r"FAA NAS Status"])
def test_no_stale_companion_identifiers(pattern):
    hits = []
    for p in repo_files():
        if p.endswith(("test_branding.py", "test_commands.py")):
            continue
        with open(p, encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if re.search(pattern, line):
                    hits.append(f"{os.path.relpath(p, ROOT)}:{n}: {line.strip()}")
    assert not hits, hits


def test_documentation_links_resolve():
    for doc in ("README.md", "CONTRIBUTING.md", "docs/meshmonitor.md", "docs/providers.md", "docs/configuration.md",
                "docs/examples.md", f"docs/releases/v{VERSION}.md", "tests/fixtures/README.md"):
        base = os.path.dirname(os.path.join(ROOT, doc))
        for target in re.findall(r"\]\(([^)#\s]+)\)", read(doc)):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            assert os.path.exists(os.path.normpath(os.path.join(base, target))), (doc, target)


def test_both_mesh_networks_documented():
    for name in ("README.md", "SECURITY.md", "docs/meshmonitor.md"):
        text = read(name)
        assert "Meshtastic" in text and "MeshCore" in text, name


def test_disclaimers_present():
    for name in ("README.md", "SECURITY.md", "LICENSE", f"docs/releases/v{VERSION}.md"):
        text = read(name)
        assert "FEMA" in text and re.search(r"not (affiliated|a replacement)", text, re.I), name
    assert "Not affiliated with FEMA or DHS" in ipaws.DISCLAIMER


def test_every_command_documented():
    readme = read("README.md")
    mm = read("docs/meshmonitor.md")
    for cmd in ("!ipaws status", "!ipaws amber", "!ipaws weather", "!ipaws tests", "!ipaws areas", "!ipaws latest",
                "!ipaws sources", "!ipaws help"):
        assert f"`{cmd}" in readme and f"`{cmd}" in mm, cmd
        assert cmd.split()[1] in ipaws.COMMAND_ALIASES


def test_every_setting_and_variable_documented():
    conf = read("docs/configuration.md")
    example = read(".env.example")
    names = {"IPAWS_" + k.upper() for k in ipaws.SETTINGS_SCHEMA}
    names |= set(re.findall(r'"(IPAWS_[A-Z_]+)"', read("ipaws_emergency_alerts.py")))
    names.discard("IPAWS_")
    for key in ipaws.SETTINGS_SCHEMA:
        assert f"`{key}`" in conf, key
    assert not sorted(n for n in names if n not in conf)
    assert not sorted(n for n in names if n not in example)


def test_every_registry_category_documented():
    conf = read("docs/configuration.md")
    for key in ipaws.CATEGORY_KEYS:
        assert f"`{key}`" in conf, key


def test_settings_page_uses_icon_and_disclaimer():
    assert "/assets/logo.svg" in ipaws.PAGE_HTML and "/favicon.ico" in ipaws.PAGE_HTML
    assert "not affiliated with or endorsed by FEMA or DHS" in ipaws.PAGE_HTML
