from unittest import TestCase

from unittest.mock import patch, PropertyMock, Mock

from qsc.core.State import State
from qsc.core.misc import logger
from qsc.core.TransactionInfo import TransactionInfo
from qsc.core.txs.TransferTransaction import TransferTransaction
from tests.misc.helper import get_alice_key, get_bob_key, get_slave_key, replacement_getTime, set_qsc_dir

logger.initialize_default()


@patch('qsc.core.txs.Transaction.logger')
class TestSimpleTransaction(TestCase):

    def __init__(self, *args, **kwargs):
        super(TestSimpleTransaction, self).__init__(*args, **kwargs)
        with set_qsc_dir('no_data'):
            self.state = State()

        self.alice = get_alice_key()
        self.bob = get_bob_key()
        self.slave = get_slave_key()

        self.alice.set_ots_index(10)
        self.maxDiff = None

    def setUp(self):
        self.tx = TransferTransaction.create(
            addrs_to=[self.bob.address],
            amounts=[100],
            message_data=None,
            fee=1,
            public_key=self.alice.pk
        )
        self.tx._data.nonce = 1

    def test_create(self, m_logger):
        # Alice sending coins to Bob
        tx = TransferTransaction.create(addrs_to=[self.bob.address],
                                        amounts=[100],
                                        message_data=None,
                                        fee=1,
                                        public_key=self.alice.pk)
        self.assertTrue(tx)

    def test_create_negative_amount(self, m_logger):
        with self.assertRaises(ValueError):
            TransferTransaction.create(addrs_to=[self.bob.address],
                                       amounts=[-100],
                                       message_data=None,
                                       fee=1,
                                       public_key=self.alice.pk)

    def test_create_negative_fee(self, m_logger):
        with self.assertRaises(ValueError):
            TransferTransaction.create(addrs_to=[self.bob.address],
                                       amounts=[-100],
                                       message_data=None,
                                       fee=-1,
                                       public_key=self.alice.pk)



    def test_validate_tx(self, m_logger):
        # If we change amount, fee, addr_from, addr_to, (maybe include key stuff) txhash should change.
        # Here we use the tx already defined in setUp() for convenience.
        # We must sign the tx before validation will work.
        self.tx.sign(self.alice)

        # We have not touched the tx: validation should pass.
        self.assertTrue(self.tx.validate_or_raise())

    def test_validate_tx2(self, m_logger):
        tx = TransferTransaction.create(
            addrs_to=[self.bob.address],
            amounts=[100],
            message_data=None,
            fee=1,
            public_key=self.alice.pk
        )
        tx.sign(self.alice)

        self.assertTrue(tx.validate_or_raise())

        tx._data.transaction_hash = b'abc'

        # Should fail, as we have modified with invalid transaction_hash
        with self.assertRaises(ValueError):
            tx.validate_or_raise()

    def test_validate_tx3(self, m_logger):
        tx = TransferTransaction.create(
            addrs_to=[self.bob.address],
            amounts=[100],
            message_data=None,
            fee=1,
            public_key=self.alice.pk
        )
        tx.sign(self.alice)
        tx._data.signature = tx.signature * 4183 + tx.signature[0:104]
        tx._data.transaction_hash = tx.generate_txhash()

        with self.assertRaises(ValueError):
            tx.validate_or_raise()



    @patch('qsc.core.txs.Transaction.config')
    def test_validate_tx_invalid(self, m_config, m_logger):
        # Test all the things that could make a TransferTransaction invalid
        self.tx.sign(self.alice)

        # Validation in creation, Protobuf, type conversion etc. gets in our way all the time!
        # So to get dirty data to the validate() function, we need PropertyMocks
        with patch('qsc.core.txs.TransferTransaction.TransferTransaction.amounts',
                   new_callable=PropertyMock) as m_amounts:
            # TX amount of 0 shouldn't be allowed.
            m_amounts.return_value = [0]
            with self.assertRaises(ValueError):
                self.tx.validate_or_raise()
        with patch('qsc.core.txs.TransferTransaction.TransferTransaction.fee', new_callable=PropertyMock) as m_fee:
            m_fee.return_value = -1
            with self.assertRaises(ValueError):
                self.tx.validate_or_raise()
        with patch('qsc.core.txs.TransferTransaction.TransferTransaction.addrs_to',
                   new_callable=PropertyMock) as m_addrs_to:
            with patch('qsc.core.txs.TransferTransaction.TransferTransaction.amounts',
                       new_callable=PropertyMock) as m_amounts:
                # Validation could fail because len(m_addrs_to) != len(m_amounts),
                # or if len(m_addrs_to) > transaction_multi_output_limit.
                # This second patch level is to make sure the only the latter case happens.
                m_amounts = [100, 100, 100, 100]
                m_config.dev.transaction_multi_output_limit = 3
                m_addrs_to.return_value = [2, 2, 2, 2]
                with self.assertRaises(ValueError):
                    self.tx.validate_or_raise()
        with patch('qsc.core.txs.TransferTransaction.TransferTransaction.addrs_to',
                   new_callable=PropertyMock) as m_addrs_to:
            # len(addrs_to) must equal len(amounts)
            m_addrs_to.return_value = [2, 2]
            with self.assertRaises(ValueError):
                self.tx.validate_or_raise()
        with patch('qsc.core.txs.TransferTransaction.TransferTransaction.addr_from',
                   new_callable=PropertyMock) as m_addr_from:
            m_addr_from.return_value = b'If this isnt invalid Ill eat my shoe'
            with self.assertRaises(ValueError):
                self.tx.validate_or_raise()
        with patch('qsc.core.txs.TransferTransaction.TransferTransaction.addrs_to',
                   new_callable=PropertyMock) as m_addrs_to:
            with patch('qsc.core.txs.TransferTransaction.TransferTransaction.amounts',
                       new_callable=PropertyMock) as m_amounts:
                m_amounts.return_value = [100, 100]
                m_addrs_to.return_value = [self.bob.address, b'If this isnt invalid Ill eat my shoe']
                with self.assertRaises(ValueError):
                    self.tx.validate_or_raise()



    def test_validate_transaction_pool(self, m_logger):
        """
        Two TransferTransactions. Although they're the same, they are signed with different OTS indexes.
        Therefore they should not conflict when they are both in the TransactionPool.
        :return:
        """
        tx = self.tx
        tx2 = TransferTransaction.create(
            addrs_to=[self.bob.address],
            amounts=[100],
            message_data=None,
            fee=1,
            public_key=self.alice.pk
        )
        tx.sign(self.alice)
        tx2.sign(self.alice)
        tx_info = Mock(autospec=TransactionInfo, transaction=tx)
        tx2_info = Mock(autospec=TransactionInfo, transaction=tx2)
        transaction_pool = [(replacement_getTime(), tx_info), (replacement_getTime(), tx2_info)]
        result = tx.validate_transaction_pool(transaction_pool)
        self.assertTrue(result)


    def test_validate_transaction_pool_different_pk_same_ots_index(self, m_logger):
        """
        Two TransferTransactions. They are signed with the same OTS indexes, but from different public keys.
        Therefore they should NOT conflict.
        :return:
        """
        tx = self.tx
        tx2 = TransferTransaction.create(
            addrs_to=[self.bob.address],
            amounts=[100],
            message_data=None,
            fee=1,
            public_key=self.bob.pk
        )

        tx.sign(self.alice)
        tx2.sign(self.bob)

        tx_info = Mock(autospec=TransactionInfo, transaction=tx)
        tx2_info = Mock(autospec=TransactionInfo, transaction=tx2)
        transaction_pool = [(replacement_getTime(), tx_info), (replacement_getTime(), tx2_info)]

        result = tx.validate_transaction_pool(transaction_pool)
        self.assertTrue(result)











    def test_affected_address(self, m_logger):
        # The default transaction params involve only two addresses.
        affected_addresses = set()
        self.tx.set_affected_address(affected_addresses)
        self.assertEqual(2, len(affected_addresses))

        # This transaction should involve 3 addresses.
        affected_addresses = set()
        tx = TransferTransaction.create(
            addrs_to=[self.bob.address, self.slave.address],
            amounts=[100, 100],
            message_data=None,
            fee=1,
            public_key=self.alice.pk
        )
        tx.set_affected_address(affected_addresses)
        self.assertEqual(3, len(affected_addresses))
