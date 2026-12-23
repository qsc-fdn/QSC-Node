from unittest import TestCase

from unittest.mock import patch

from qsc.core import config
from qsc.core.Indexer import Indexer
from qsc.core.misc import logger
from qsc.core.State import State
from qsc.core.StateContainer import StateContainer
from qsc.core.OptimizedAddressState import OptimizedAddressState
from qsc.core.txs.TokenTransaction import TokenTransaction
from qsc.generated import qsc_pb2
from tests.misc.helper import get_alice_key, get_bob_key, get_slave_key, set_qsc_dir, \
    MAINNET_UNKNOWN_HASH_FN_ADDRESS

logger.initialize_default()


@patch('qsc.core.txs.Transaction.logger')
class TestTokenTransaction(TestCase):

    def __init__(self, *args, **kwargs):
        super(TestTokenTransaction, self).__init__(*args, **kwargs)
        with set_qsc_dir('no_data'):
            self.state = State()
        self.alice = get_alice_key()
        self.bob = get_bob_key()
        self._decimals = 15

        self.alice.set_ots_index(10)
        self.maxDiff = None

    def setUp(self):
        self.initial_balances_valid = [qsc_pb2.AddressAmount(address=self.alice.address, amount=1000),
                                       qsc_pb2.AddressAmount(address=self.bob.address, amount=1000)]

        self.params = {"symbol": b'QRL',
                       "name": b'Quantum Resistant Ledger',
                       "owner": self.alice.address,
                       "decimals": self._decimals,
                       "initial_balances": self.initial_balances_valid,
                       "fee": 1,
                       "public_key": self.alice.pk}

    def make_tx(self, **kwargs):
        self.params.update(kwargs)
        tx = TokenTransaction.create(**self.params)
        return tx

    def test_create(self, m_logger):
        # Alice creates Token
        initial_balances = list()
        initial_balances.append(qsc_pb2.AddressAmount(address=self.alice.address,
                                                      amount=400000000))
        initial_balances.append(qsc_pb2.AddressAmount(address=self.bob.address,
                                                      amount=200000000))

        tx = self.make_tx(decimals=4, initial_balances=initial_balances)

        self.assertTrue(tx)

    def test_create_negative_fee(self, m_logger):
        with self.assertRaises(ValueError):
            TokenTransaction.create(symbol=b'QRL',
                                    name=b'Quantum Resistant Ledger',
                                    owner=self.alice.address,
                                    decimals=4,
                                    initial_balances=[],
                                    fee=-1,
                                    public_key=self.alice.pk)

    def test_create_duplicate_initial_balance_overflow_fails(self, m_logger):
        # Two initial_balances entries for the SAME address, each individually a
        # valid uint64, but whose aggregate exceeds uint64. apply() merges
        # duplicate recipients, so without an aggregate bound this would pass
        # validation and then overflow the protobuf uint64 TokenBalance.balance
        # during state application. Validation must reject it up front.
        max_u64 = 2 ** 64 - 1
        initial_balances = [qsc_pb2.AddressAmount(address=self.alice.address, amount=max_u64),
                            qsc_pb2.AddressAmount(address=self.alice.address, amount=1)]
        with self.assertRaises(ValueError):
            self.make_tx(decimals=0, initial_balances=initial_balances)

    def test_create_initial_balance_sum_overflow_distinct_addresses_fails(self, m_logger):
        # The bound is on the total supply, not just on duplicate addresses:
        # supply must fit in uint64 so that no balance can overflow across the
        # token's lifetime (creation and conserved transfers).
        half = 2 ** 63
        initial_balances = [qsc_pb2.AddressAmount(address=self.alice.address, amount=half),
                            qsc_pb2.AddressAmount(address=self.bob.address, amount=half)]
        with self.assertRaises(ValueError):
            self.make_tx(decimals=0, initial_balances=initial_balances)

    def test_create_initial_balance_sum_equals_max_uint64_allowed(self, m_logger):
        # Boundary: a total supply of exactly uint64 max must still be accepted
        # (guards against a regression to a `>=` off-by-one).
        max_u64 = 2 ** 64 - 1
        initial_balances = [qsc_pb2.AddressAmount(address=self.alice.address, amount=max_u64 - 1),
                            qsc_pb2.AddressAmount(address=self.alice.address, amount=1)]
        tx = self.make_tx(decimals=0, initial_balances=initial_balances)
        self.assertIsNotNone(tx)



    def test_validate_tx(self, m_logger):
        initial_balances = list()
        initial_balances.append(qsc_pb2.AddressAmount(address=self.alice.address,
                                                      amount=400000000))
        initial_balances.append(qsc_pb2.AddressAmount(address=self.bob.address,
                                                      amount=200000000))

        tx = self.make_tx(decimals=4, initial_balances=initial_balances)

        # We must sign the tx before validation will work.
        tx.sign(self.alice)

        # We have not touched the tx: validation should pass.
        self.assertTrue(tx.validate_or_raise())

    def test_validate_tx2(self, m_logger):
        initial_balances = list()
        initial_balances.append(qsc_pb2.AddressAmount(address=self.alice.address,
                                                      amount=10000000000000000001))
        initial_balances.append(qsc_pb2.AddressAmount(address=self.bob.address,
                                                      amount=10000000000000000001))

        # Transaction Validation should fail as the decimals is higher than the possible decimals
        with self.assertRaises(ValueError):
            self.make_tx(decimals=4, initial_balances=initial_balances)

    def test_validate_tx3(self, m_logger):
        initial_balances = list()
        initial_balances.append(qsc_pb2.AddressAmount(address=self.alice.address,
                                                      amount=1000 * 10 ** self._decimals))
        initial_balances.append(qsc_pb2.AddressAmount(address=self.bob.address,
                                                      amount=1000 * 10 ** self._decimals))

        tx = self.make_tx(initial_balances=initial_balances)

        # We must sign the tx before validation will work.
        tx.sign(self.alice)

        # We have not touched the tx: validation should pass.
        self.assertTrue(tx.validate_or_raise())

    def test_validate_tx4(self, m_logger):
        initial_balances = list()
        initial_balances.append(qsc_pb2.AddressAmount(address=self.alice.address,
                                                      amount=1000 * 10 ** self._decimals))
        initial_balances.append(qsc_pb2.AddressAmount(address=self.bob.address,
                                                      amount=1000 * 10 ** self._decimals))

        tx = self.make_tx(initial_balances=initial_balances)

        tx.sign(self.alice)

        self.assertTrue(tx.validate_or_raise())

        tx._data.transaction_hash = b'abc'

        with self.assertRaises(ValueError):
            tx.validate_or_raise()


        # Invalid initial balances... -1!
        # tx = self.make_tx()
        # tx.sign(self.alice)
        # with patch('qsc.core.txs.TokenTransaction.TokenTransaction.initial_balances', new_callable=PropertyMock) as m_i_balances:
        #     m_i_balances.return_value = [-1, -1]
        #     with self.assertRaises(ValueError):
        #         tx.validate_or_raise()

    @patch('qsc.core.txs.Transaction.Transaction.validate_slave', return_value=True)
    def test_validate_extended_mainnet_unknown_hash_function_holder(self, m_validate_slave, m_logger):
        """
        theQRL/QRL#1816: mirrors token tx 7e94193f...22f1 (mainnet block 1796388),
        whose initial_balances pay a holder with descriptor byte 0x0c. On the QRL
        chain that holder had to be accepted; here no scheme can spend it, so the
        initial_balances address check refuses the transaction.
        """
        alice_address_state = OptimizedAddressState.get_default(self.alice.address)
        alice_address_state.pbdata.balance = 100

        initial_balances = [qsc_pb2.AddressAmount(address=self.alice.address, amount=150000000000000000),
                            qsc_pb2.AddressAmount(address=MAINNET_UNKNOWN_HASH_FN_ADDRESS, amount=150000000000000000)]
        tx = self.make_tx(symbol=b'QRL', name=b'QUANTA', decimals=10, initial_balances=initial_balances)
        tx.sign(self.alice)

        state_container = StateContainer(addresses_state={alice_address_state.address: alice_address_state},
                                         tokens=Indexer(b'token', None),
                                         slaves=Indexer(b'slave', None),
                                         lattice_pk=Indexer(b'lattice_pk', None),
                                         multi_sig_spend_txs=dict(),
                                         votes_stats=dict(),
                                         block_number=1,
                                         total_coin_supply=1000,
                                         current_dev_config=config.dev,
                                         write_access=True,
                                         my_db=self.state._db,
                                         batch=None)
        self.assertFalse(tx._validate_extended(state_container))

    def test_affected_address(self, m_logger):
        tx = TokenTransaction.create(**self.params)
        # Default params should result in 2 affected addresses
        result = set()
        tx.set_affected_address(result)
        self.assertEqual(2, len(result))

        # If the slave is a recipient of tokens, he should be included too.
        slave = get_slave_key()
        result = set()
        self.initial_balances_valid.append(qsc_pb2.AddressAmount(address=slave.address, amount=1000))
        tx = TokenTransaction.create(symbol=b'QRL',
                                     name=b'Quantum Resistant Ledger',
                                     owner=self.alice.address,
                                     decimals=15,
                                     initial_balances=self.initial_balances_valid,
                                     fee=1,
                                     public_key=self.alice.pk)
        tx.set_affected_address(result)
        self.assertEqual(3, len(result))

    # def test_validate_tx_max_size(self, m_logger):
    #     symbol = b'0' * config.dev.max_token_symbol_length
    #     name = b'0' * config.dev.max_token_name_length
    #     initial_balances = []
    #     for i in range(config.dev.transaction_multi_output_limit):
    #         initial_balances.append(qsc_pb2.AddressAmount(address=get_random_key().address, amount=2**64-1))
    #
    #     tx = TokenTransaction.create(symbol=symbol,
    #                                  name=name,
    #                                  owner=get_random_key().address,
    #                                  decimals=16,
    #                                  initial_balances=initial_balances,
    #                                  fee=2**64-1,
    #                                  public_key=self.alice.pk,
    #                                  master_addr=self.bob.address)
    #     tx._data.nonce = 2**64 - 1
    #     tx.sign(self.alice)
    #     tx._data.signature = b'8' * 3140  # max expected signature size based on height 30
    #
    #     self.assertEqual(tx.size, tx.max_size_limit)
    #     self.assertTrue(tx._validate_custom())
    #
    # def test_validate_tx_exceeds_max_size(self, m_logger):
    #     symbol = b'0' * config.dev.max_token_symbol_length
    #     name = b'0' * config.dev.max_token_name_length
    #     initial_balances = []
    #     for i in range(config.dev.transaction_multi_output_limit):
    #         initial_balances.append(qsc_pb2.AddressAmount(address=get_random_key().address, amount=2**64-1))
    #
    #     tx = TokenTransaction.create(symbol=symbol,
    #                                  name=name,
    #                                  owner=get_random_key().address,
    #                                  decimals=0,
    #                                  initial_balances=initial_balances,
    #                                  fee=2**64-1,
    #                                  public_key=self.alice.pk,
    #                                  master_addr=self.bob.address)
    #     tx._data.nonce = 2**64 - 1
    #     tx.sign(self.alice)
    #     tx._data.signature = b'8' * 3141  # 1 byte over max expected signature size
    #
    #     self.assertGreater(tx.size, tx.max_size_limit)
    #     self.assertFalse(tx._validate_custom())
