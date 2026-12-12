import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["BANK_DB"] = str(Path(tempfile.mkdtemp()) / "bank.db")
os.environ["MODEL"] = "offline"
os.environ["RETRY_BACKOFF_S"] = "0"

import pytest  # noqa: E402

from app import service  # noqa: E402
from bank import services, store  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_bank():
    store.seed(reset=True)
    services.set_fault("none")
    service._hits.clear()
    yield


@pytest.fixture
def chat():
    """Returns say(text) for a logged-in customer, plus helpers."""
    class Chat:
        def __init__(self, customer_id="C1001"):
            self.customer_id = customer_id
            s = service.login(customer_id)
            self.token, self.thread = s["session_token"], s["thread_id"]

        def say(self, text):
            return service.handle_message(self.token, self.thread, text)

        def otp(self):
            return self.say(services.current_otp(self.token))

        def card(self):
            return services.get_customer(self.customer_id)["card"]["status"]

    return Chat
