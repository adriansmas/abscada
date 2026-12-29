import pytest
from abscada import i18n, scripting
from abscada.script_runner import TEXTS, Context


def test_the_process_of_the_scripts_speaks_the_language_of_the_application(monkeypatch):
    assert scripting.runner_texts().keys() == TEXTS.keys()
    english = i18n.load_catalog("en")
    monkeypatch.setattr(scripting, "tr", lambda text, **values: english[text])
    context = Context(dict(event="test", samples={"V": dict(value=1, quality="bad")}, texts=scripting.runner_texts()))
    with pytest.raises(ValueError, match="V: quality bad"):
        context.read("V")
    with pytest.raises(ValueError, match="from 0 to 86400 seconds"):
        context.sleep(-1)
    with pytest.raises(ValueError, match="V: calidad bad"):      # without a Runtime, as written
        Context(dict(event="test", samples={"V": dict(value=1, quality="bad")})).read("V")
