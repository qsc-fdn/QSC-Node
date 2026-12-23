# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import json
import os
import shutil
import tempfile
from unittest import TestCase, mock

from click.testing import CliRunner

from qsc.cli import qrl as qrl_cli
from qsc.core.Wallet import Wallet
from qsc.crypto.bip39_derivation import derive_keypair

PHRASE = ('abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon abandon '
          'abandon abandon abandon abandon abandon abandon abandon art')


class TestCLIBIP39(TestCase):
    def setUp(self):
        self.runner = CliRunner(env={"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"})
        self.prev_dir = os.getcwd()
        self.temp_dir = tempfile.mkdtemp()
        os.chdir(self.temp_dir)

    def tearDown(self):
        os.chdir(self.prev_dir)
        shutil.rmtree(self.temp_dir)

    def _wallet(self):
        with open(os.path.join(self.temp_dir, 'wallet.json')) as infile:
            return json.load(infile)

    def test_no_option_or_envvar_for_phrase(self):
        command = qrl_cli.commands['wallet_recover']
        names = [p.name for p in command.params]
        self.assertNotIn('mnemonic', names)
        self.assertNotIn('phrase', names)
        result = self.runner.invoke(qrl_cli, ['wallet_recover', '--seed-type=mnemonic'],
                                    env={'QSC_MNEMONIC': PHRASE})
        self.assertNotEqual(0, result.exit_code)
        self.assertFalse(os.path.exists(os.path.join(self.temp_dir, 'wallet.json')))

    def test_wallet_recover_mnemonic(self):
        result = self.runner.invoke(
            qrl_cli,
            ['wallet_recover', '--seed-type=mnemonic', '--hash_function=slh_dsa_sha2_256s',
             '--index=2'],
            input='\n'.join([PHRASE, '', 'y', 'y', 'secret', 'secret']) + '\n')
        self.assertEqual(0, result.exit_code, result.output)
        self.assertNotIn(PHRASE, result.output)
        wallet_json = self._wallet()
        self.assertTrue(wallet_json['encrypted'])
        stored = wallet_json['addresses'][0]
        self.assertEqual('slh_dsa_sha2_256s', stored['hashFunction'])
        self.assertEqual(2, stored['index'])
        self.assertNotEqual(PHRASE, stored['mnemonic'])
        expected = derive_keypair(PHRASE, 'slh_dsa_sha2_256s', 2)
        self.assertEqual(expected.qaddress.lower(), stored['address'].lower())

        wallet = Wallet(os.path.join(self.temp_dir, 'wallet.json'))
        wallet.decrypt('secret')
        self.assertEqual(expected.qaddress, wallet.get_key_by_index(0).qaddress)
        self.assertEqual(PHRASE, wallet.address_items[0].mnemonic)
        self.assertEqual(expected.pk, wallet.get_key_by_index(0).pk)

    def test_wallet_add_new_phrase_and_secret(self):
        with mock.patch('qsc.cli.bip39.generate_mnemonic', return_value=PHRASE):
            result = self.runner.invoke(qrl_cli, ['wallet_add', '--new-phrase'],
                                        input='y\nsecret\nsecret\n')
        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn(PHRASE, result.output)
        wallet_json = self._wallet()
        self.assertTrue(wallet_json['encrypted'])
        self.assertEqual(derive_keypair(PHRASE, 'ml_dsa_44', 0).qaddress.lower(),
                         wallet_json['addresses'][0]['address'].lower())

        result = self.runner.invoke(qrl_cli, ['wallet_secret', '--wallet-idx=0'],
                                    input='secret\n')
        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn(PHRASE, result.output)

    def test_wallet_add_from_phrase_existing_encrypted_wallet(self):
        result = self.runner.invoke(qrl_cli, ['wallet_gen', '--encrypt'],
                                    input='secret\nsecret\n')
        self.assertEqual(0, result.exit_code, result.output)
        first = self._wallet()['addresses'][0]

        result = self.runner.invoke(
            qrl_cli,
            ['wallet_add', '--from-phrase', '--hash_function=ml_dsa_65', '--index=1'],
            input='\n'.join(['secret', PHRASE, '']) + '\n')
        self.assertEqual(0, result.exit_code, result.output)
        self.assertNotIn(PHRASE, result.output)
        wallet_json = self._wallet()
        self.assertTrue(wallet_json['encrypted'])
        self.assertEqual(first['address'], wallet_json['addresses'][0]['address'])
        self.assertEqual(derive_keypair(PHRASE, 'ml_dsa_65', 1).qaddress.lower(),
                         wallet_json['addresses'][1]['address'].lower())
        self.assertEqual(1, wallet_json['addresses'][1]['index'])

    def test_wallet_add_phrase_declined_does_not_save(self):
        result = self.runner.invoke(qrl_cli, ['wallet_add', '--new-phrase'],
                                    input='n\nsecret\nsecret\n')
        self.assertIn('not saved', result.output)
        self.assertFalse(os.path.exists(os.path.join(self.temp_dir, 'wallet.json')))

    def test_wallet_add_rejects_both_phrase_flags(self):
        result = self.runner.invoke(
            qrl_cli, ['wallet_add', '--from-phrase', '--new-phrase'])
        self.assertIn('Use only one of', result.output)
        self.assertFalse(os.path.exists(os.path.join(self.temp_dir, 'wallet.json')))

    def test_wallet_add_from_phrase_encrypts_new_wallet_with_passphrase(self):
        result = self.runner.invoke(
            qrl_cli,
            ['wallet_add', '--from-phrase', '--hash_function=ml_dsa_44',
             '--index=2'],
            input='\n'.join([PHRASE, 'my passphrase', 'y', 'secret',
                             'secret']) + '\n')
        self.assertEqual(0, result.exit_code, result.output)
        self.assertNotIn(PHRASE, result.output)
        wallet_json = self._wallet()
        self.assertTrue(wallet_json['encrypted'])
        stored = wallet_json['addresses'][0]
        self.assertEqual(2, stored['index'])
        self.assertNotIn(PHRASE, stored['mnemonic'])
        expected = derive_keypair(PHRASE, 'ml_dsa_44', 2, 'my passphrase')
        self.assertEqual(expected.qaddress.lower(), stored['address'].lower())

    def test_wallet_add_from_phrase_invalid_phrase(self):
        bad = PHRASE.rsplit(' ', 1)[0] + ' abandon'
        result = self.runner.invoke(qrl_cli, ['wallet_add', '--from-phrase'],
                                    input='\n'.join([bad, '']) + '\n')
        self.assertIn('Invalid phrase', result.output)
        self.assertFalse(os.path.exists(os.path.join(self.temp_dir, 'wallet.json')))

    def test_wallet_recover_mnemonic_declined_and_invalid(self):
        bad = PHRASE.rsplit(' ', 1)[0] + ' abandon'
        result = self.runner.invoke(
            qrl_cli, ['wallet_recover', '--seed-type=mnemonic'],
            input='\n'.join([bad, '']) + '\n')
        self.assertIn('Invalid phrase', result.output)
        self.assertFalse(os.path.exists(os.path.join(self.temp_dir, 'wallet.json')))
        result = self.runner.invoke(
            qrl_cli, ['wallet_recover', '--seed-type=mnemonic'],
            input='\n'.join([PHRASE, '', 'n']) + '\n')
        self.assertEqual(0, result.exit_code, result.output)
        self.assertFalse(os.path.exists(os.path.join(self.temp_dir, 'wallet.json')))

    def test_wallet_recover_mnemonic_into_encrypted_wallet_and_duplicate(self):
        result = self.runner.invoke(qrl_cli, ['wallet_gen', '--encrypt'],
                                    input='secret\nsecret\n')
        self.assertEqual(0, result.exit_code, result.output)
        result = self.runner.invoke(
            qrl_cli,
            ['wallet_recover', '--seed-type=mnemonic',
             '--hash_function=ml_dsa_65', '--index=1'],
            input='\n'.join([PHRASE, '', 'y', 'secret']) + '\n')
        self.assertEqual(0, result.exit_code, result.output)
        wallet_json = self._wallet()
        self.assertEqual(2, len(wallet_json['addresses']))
        self.assertEqual(
            derive_keypair(PHRASE, 'ml_dsa_65', 1).qaddress.lower(),
            wallet_json['addresses'][1]['address'].lower())
        result = self.runner.invoke(
            qrl_cli,
            ['wallet_recover', '--seed-type=mnemonic',
             '--hash_function=ml_dsa_65', '--index=1'],
            input='\n'.join([PHRASE, '']) + '\n')
        self.assertIn('already in the wallet list', result.output)
        self.assertEqual(2, len(self._wallet()['addresses']))

    def test_wallet_secret_without_phrase_shows_placeholder(self):
        result = self.runner.invoke(
            qrl_cli, ['wallet_gen', '--hash_function=ml_dsa_44'])
        self.assertEqual(0, result.exit_code, result.output)
        result = self.runner.invoke(qrl_cli,
                                    ['wallet_secret', '--wallet-idx=0'])
        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn('(not available; use hexseed)', result.output)
