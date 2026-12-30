"""Check the audience cues that the tracker needs without the model dependencies."""

import subprocess
import sys

from smartnotice.modeling.lexicon import load_lexicon


def test_cues_and_app_load_without_model_libraries():
    code = (
        "import sys, smartnotice.modeling.audience_cues, smartnotice.app.decisions;"
        "assert not {'sklearn', 'scipy', 'lightgbm'} & sys.modules.keys()"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_lexicon_ships_with_the_package():
    lexicon, digest = load_lexicon()
    assert "CNTT" in lexicon.majors
    assert digest == "85b63ba777478027fc2e2446f57cf69e313864873cb217186c1bee3ba9ef76e9"
