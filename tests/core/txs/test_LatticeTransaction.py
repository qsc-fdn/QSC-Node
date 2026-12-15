from unittest import TestCase

from unittest.mock import patch

from qsc.core.misc import logger
from tests.misc.helper import get_alice_key, get_bob_key

logger.initialize_default()


@patch('qsc.core.txs.Transaction.logger')
class TestLatticeTransaction(TestCase):

    def setUp(self):
        self.alice = get_alice_key()
        self.bob = get_bob_key()


