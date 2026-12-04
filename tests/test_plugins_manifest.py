"""The plugin manifest: the YAML subset, validation, permission names and scopes.

    python -m pytest tests/test_plugins_manifest.py
"""

from __future__ import annotations

import json

import pytest

from plugins import ManifestError
from plugins import manifest as m

GOOD = """\
id: slack-digest            # a comment
name: "Slack # digest"
version: 0.1.0
api: 1
entry: main.py
permissions:
  - net:API.Slack.com
  - task.write
  - task.write
hooks: []
ui:
- type: form
  fields: [a, 'b c']
  nested:
    x: 1
- type: text
config: {channel: general, limit: 5}
"""


def test_yaml_subset_parses_maps_lists_flows_and_comments():
    d = m.parse_yaml(GOOD)
    assert d["name"] == "Slack # digest"
    assert d["version"] == "0.1.0"                 # a version stays a string
    assert d["ui"] == [{"type": "form", "fields": ["a", "b c"], "nested": {"x": 1}},
                       {"type": "text"}]
    assert d["config"] == {"channel": "general", "limit": 5}
    assert d["hooks"] == []


@pytest.mark.parametrize("text", [
    "a: 1\na: 2\n",            # duplicate key
    "a: &x 1\n",               # anchors
    "a: 'open\n",              # unterminated string
    "a:\n\tb: 1\n",            # tabs
    "a: 1\n   b: 2\n",          # stray indentation
    "a: [1, 2\n",              # unterminated flow
])
def test_yaml_subset_refuses_what_it_does_not_speak(text):
    with pytest.raises(ManifestError):
        m.parse_yaml(text)


def test_validate_normalizes_and_dedupes(tmp_path):
    (tmp_path / "main.py").write_text("def register(ctx): pass\n", encoding="utf-8")
    (tmp_path / "plugin.yaml").write_text(GOOD, encoding="utf-8")
    man = m.load(tmp_path)
    assert man["id"] == "slack-digest"
    assert man["permissions"] == ["net:api.slack.com", "task.write"]
    assert man["config"]["channel"] == "general"
    assert man["manifest_file"] == "plugin.yaml"


def test_json_manifest_is_accepted(tmp_path):
    (tmp_path / "plugin.json").write_text(json.dumps(
        {"id": "j", "name": "J", "version": "1.2.3", "api": 1, "permissions": ["node.write"]}),
        encoding="utf-8")
    assert m.load(tmp_path)["permissions"] == ["node.write"]


@pytest.mark.parametrize("patch,needle", [
    ({"id": "Bad_Id"}, "id:"),
    ({"id": "-x"}, "id:"),
    ({"version": "1.0"}, "version"),
    ({"version": 1}, "version"),
    ({"api": 2}, "api: 2"),
    ({"api": True}, "api"),
    ({"entry": "../evil.py"}, "entry"),
    ({"entry": "/abs.py"}, "entry"),
    ({"entry": "main.sh"}, "entry"),
    ({"entry": "missing.py"}, "not a file"),
    ({"permissions": ["net:"]}, "empty scope"),
    ({"permissions": ["task.write:x"]}, "takes no scope"),
    ({"permissions": ["root"]}, "unknown permission"),
    ({"permissions": "net"}, "permissions: a list"),
    ({"hooks": {}}, "hooks: a list"),
    ({"config": []}, "config: a mapping"),
])
def test_invalid_manifests_are_refused_with_the_reason(tmp_path, patch, needle):
    base = {"id": "ok", "name": "Ok", "version": "0.1.0", "api": 1}
    base.update(patch)
    with pytest.raises(ManifestError) as e:
        m.validate(base, tmp_path)
    assert needle in str(e.value)


def test_no_manifest_is_an_error(tmp_path):
    with pytest.raises(ManifestError):
        m.load(tmp_path)


def test_unknown_keys_are_kept_aside_not_fatal():
    out = m.validate({"id": "a", "version": "0.1.0", "api": 1, "colour": "red"})
    assert out["unknown_keys"] == ["colour"]
    assert out["name"] == "a"


def test_perm_parsing_and_scope_rules():
    assert m.parse_perm("net:Example.COM") == ("net", "example.com")
    assert m.parse_perm("task.write") == ("task.write", None)
    assert m.parse_perm("fs.read:/a/b/") == ("fs.read", "/a/b")
    assert m.scope_covers("net", None, "x.com")
    assert m.scope_covers("net", "x.com", "X.com")
    assert not m.scope_covers("net", "x.com", "evil-x.com")
    assert not m.scope_covers("net", "x.com", "sub.x.com")
    assert m.scope_covers("fs.read", "/a", "/a/b/c")
    assert not m.scope_covers("fs.read", "/a", "/ab")
    assert not m.scope_covers("fs.read", "/a", None)
    assert m.specificity("fs.read", "/a/b") > m.specificity("fs.read", "/a") > m.specificity("fs.read", None)


def test_is_declared():
    man = {"permissions": ["net:api.x.com", "fs.read:/data", "subprocess"]}
    assert m.is_declared(man, "net", "api.x.com")
    assert not m.is_declared(man, "net", "other.com")
    assert not m.is_declared(man, "net", None)
    assert m.is_declared(man, "fs.read", "/data/f.txt")
    assert m.is_declared(man, "subprocess", "git")
    assert not m.is_declared(man, "task.write", None)
