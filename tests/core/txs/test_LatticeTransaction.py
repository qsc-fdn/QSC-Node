from unittest import TestCase

from unittest.mock import patch

from qsc.core.misc import logger
from tests.misc.helper import get_alice_xmss, get_bob_xmss

logger.initialize_default()


@patch('qsc.core.txs.Transaction.logger')
class TestLatticeTransaction(TestCase):

    def setUp(self):
        self.alice = get_alice_xmss()
        self.bob = get_bob_xmss()


