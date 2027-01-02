"""Adding the MCP server to an agent and taking it out again."""
import json
import sys

import pytest

import greysearch_cli


@pytest.fixture
def run(monkeypatch, tmp_path):
    def call(*words):
        monkeypatch.setattr(sys, "argv", [str(tmp_path / "bin" / "greysearch"), *words])
        return greysearch_cli.main()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return call


def test_a_settings_file_gets_the_server_and_keeps_the_rest(run, tmp_path):
    file = tmp_path / "agent.json"
    file.write_text('{"theme": "dark", "mcpServers": {"other": {"command": "x"}}}')
    assert run("connect", "--file", str(file)) == 0
    data = json.loads(file.read_text())
    assert data["theme"] == "dark" and data["mcpServers"]["other"] == {"command": "x"}
    assert data["mcpServers"]["greysearch"] == {"command": str(tmp_path / "bin" / "greysearch"), "args": ["mcp"]}
    assert run("disconnect", "--file", str(file)) == 0
    assert list(json.loads(file.read_text())["mcpServers"]) == ["other"]


def test_an_agent_is_found_by_its_settings_folder(run, tmp_path):
    (tmp_path / ".config" / "opencode").mkdir(parents=True)
    assert run("connect") == 0
    data = json.loads((tmp_path / ".config" / "opencode" / "opencode.json").read_text())
    assert data["mcp"]["greysearch"]["command"] == [str(tmp_path / "bin" / "greysearch"), "mcp"]


def test_without_an_agent_the_settings_are_printed(run, capsys):
    assert run("connect") == 0
    assert '"mcpServers"' in capsys.readouterr().out


def test_an_unknown_agent_is_refused(run):
    assert run("connect", "--agent", "nobody") == 2
