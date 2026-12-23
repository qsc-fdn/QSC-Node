#!/usr/bin/env python3
import os
from binascii import hexlify, a2b_base64
from collections import namedtuple
from decimal import Decimal
from typing import List

import click
# Not used directly here, but the CLI tests patch ``qsc.cli.grpc`` to stub the
# node connection, so the name has to stay importable from this module.
import grpc  # noqa: F401  (patched by tests)
import simplejson as json
from google.protobuf.json_format import MessageToDict
from qsc.crypto.qrllib_compat import hstr2bin, bin2hstr

from qsc.core import config
from qsc.core.Wallet import Wallet, WalletDecryptionError
from qsc.core.misc.helper import parse_hexblob, parse_qaddress
from qsc.core.AddressState import AddressState
from qsc.core.MultiSigAddressState import MultiSigAddressState
from qsc.core.txs.MessageTransaction import MessageTransaction
from qsc.core.txs.SlaveTransaction import SlaveTransaction
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
from qsc.core.txs.RegisterValidatorTransaction import RegisterValidatorTransaction
from qsc.core.txs.TokenTransaction import TokenTransaction
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.TransferTokenTransaction import TransferTokenTransaction
from qsc.core.txs.TransferTransaction import TransferTransaction
from qsc.core.txs.multisig.MultiSigCreate import MultiSigCreate
from qsc.core.txs.multisig.MultiSigSpend import MultiSigSpend
from qsc.crypto.misc import address_from_pk
from qsc.crypto.slhdsa import (is_slhdsa_key, scheme_from_public_key, SCHEMES as SLHDSA_SCHEMES,
                               SECRET_KEY_SIZE as SLHDSA_SECRET_KEY_SIZE, KeyPair as SLHDSAKey)
from qsc.crypto import bip39
from qsc.crypto.bip39_derivation import derive_keypair
from qsc.generated import qsc_pb2_grpc, qsc_pb2

ENV_qsc_WALLET_DIR = 'ENV_qsc_WALLET_DIR'

SIGNATURE_SCHEME_CHOICES = ['daily', 'critical'] + list(SLHDSA_SCHEMES)


def _daily_signature_scheme():
    scheme = getattr(config.user, 'daily_signature_scheme', 'ml_dsa_44')
    return scheme if scheme in SIGNATURE_SCHEME_CHOICES else 'ml_dsa_44'

OutputMessage = namedtuple('OutputMessage', 'error address_items balance_items')
BalanceItem = namedtuple('BalanceItem', 'address balance')

CONNECTION_TIMEOUT = 5


class CLIContext(object):
    def __init__(self, verbose, host, port_public, wallet_dir, output_json):
        self.verbose = verbose
        self.host = host
        self.port_public = port_public

        self.wallet_dir = os.path.abspath(wallet_dir)
        self.wallet_path = os.path.join(self.wallet_dir, 'wallet.json')
        self.output_json = output_json

    def get_stub_public_api(self):
        node_public_address = '{}:{}'.format(self.host, self.port_public)
        from qsc.core.misc.grpc_config import channel
        channel = channel(node_public_address)
        return qsc_pb2_grpc.PublicAPIStub(channel)


def _serialize_output(ctx, addresses: List[OutputMessage], source_description) -> dict:
    if len(addresses) == 0:
        msg = {'error': 'No wallet found at {}'.format(source_description), 'wallets': []}
        return msg

    msg = {'error': None, 'wallets': []}

    for pos, item in enumerate(addresses):
        try:
            balance_unshored = Decimal(_public_get_address_balance(ctx, item.qaddress)) / config.dev.shor_per_quanta
            balance = '{:5.8f}'.format(balance_unshored)
        except Exception as e:
            msg['error'] = str(e)
            balance = '?'

        msg['wallets'].append({
            'number': pos,
            'address': item.qaddress,
            'balance': balance,
            'hash_function': item.hashFunction
        })
    return msg


def validate_ots_index(ots_key_index, src_key, prompt=True):
    # The top `reserved_ots_keys` OTS keys are kept in reserve for the final
    # "transfer all" sweep (see `tx_transfer_all`), so normal transactions may
    # only use the keys below them. Otherwise the reserve would be consumed and
    # the funds could end up locked once every key has been used. A wallet may
    # reserve more, but never fewer than the protocol (consensus) minimum.
    reserved = max(config.user.reserved_ots_keys, config.RESERVED_OTS_KEYS)
    max_normal_index = src_key.number_signatures - reserved - 1
    while not (0 <= ots_key_index <= max_normal_index):
        if prompt:
            ots_key_index = click.prompt('OTS key Index [{}..{}]'.format(0, max_normal_index), type=int)
            prompt = False
        else:
            click.echo("OTS key index must be between {} and {} (inclusive)".format(0, max_normal_index))
            quit(1)

    return ots_key_index


def _resolve_ots_index(ots_key_index, src_key):
    """
    Resolve and validate the OTS index to sign with.

    When ``--ots_key_index`` is omitted, continue from the wallet's stored next
    index. A fixed default (the previous behaviour, index 1) would sign every
    invocation with the same one-time key and leak the private key.
    """
    if is_slhdsa_key(src_key):
        # Stateless: no OTS index to resolve or persist.
        return None
    if ots_key_index is None:
        ots_key_index = src_key.ots_index
    if ots_key_index < src_key.ots_index:
        click.echo("OTS index {} has already been used (the wallet is at {}). "
                   "Reusing a one-time key would leak the private key."
                   .format(ots_key_index, src_key.ots_index))
        quit(1)
    ots_key_index = validate_ots_index(ots_key_index, src_key)
    src_key.set_ots_index(ots_key_index)
    return ots_key_index


def _persist_ots_index(ctx, qaddress: str, ots_index: int):
    """
    Persist the address's next OTS index after signing, so a later CLI
    invocation does not reuse the one-time key that was just consumed.
    """
    try:
        wallet = Wallet(wallet_path=ctx.obj.wallet_path)
        idx, item = wallet.get_address_item(qaddress)
        if idx is None:
            return
        if ots_index > item.index:
            wallet.set_ots_index(idx, ots_index)
    except Exception as e:
        click.echo("Warning: could not persist the OTS index: {}".format(e))


def get_item_from_wallet(wallet, wallet_idx):
    if 0 <= wallet_idx < len(wallet.address_items):
        return wallet.address_items[wallet_idx]

    click.echo('Wallet index not found {}'.format(wallet_idx), color='yellow')
    return None


def _print_addresses(ctx, addresses: List[OutputMessage], source_description):
    def _normal(wallet):
        return "{:<8}{:<83}{:<13}".format(wallet['number'], wallet['address'], wallet['balance'])

    def _verbose(wallet):
        return "{:<8}{:<83}{:<13}{}".format(
            wallet['number'], wallet['address'], wallet['balance'], wallet['hash_function']
        )

    output = _serialize_output(ctx, addresses, source_description)
    if ctx.obj.output_json:
        output["location"] = source_description
        click.echo(json.dumps(output))
    else:
        if output['error'] and output['wallets'] == []:
            click.echo(output['error'])
        else:
            click.echo("Wallet at          : {}".format(source_description))
            if ctx.obj.verbose:
                header = "{:<8}{:<83}{:<13}{:<8}".format('Number', 'Address', 'Balance', 'Hash')
                divider = ('-' * 112)
            else:
                header = "{:<8}{:<83}{:<13}".format('Number', 'Address', 'Balance')
                divider = ('-' * 101)
            click.echo(header)
            click.echo(divider)

            for wallet in output['wallets']:
                if ctx.obj.verbose:
                    click.echo(_verbose(wallet))
                else:
                    click.echo(_normal(wallet))


def _public_get_address_balance(ctx, address):
    stub = ctx.obj.get_stub_public_api()
    get_address_state_req = qsc_pb2.GetAddressStateReq(address=parse_qaddress(address))
    get_optimized_address_state_resp = stub.GetOptimizedAddressState(get_address_state_req, timeout=CONNECTION_TIMEOUT)
    return get_optimized_address_state_resp.state.balance


def _node_next_height(ctx) -> int:
    """Ask the node which height the next transaction will land in."""
    try:
        stub = ctx.obj.get_stub_public_api()
        height = stub.GetHeight(qsc_pb2.GetHeightReq(), timeout=CONNECTION_TIMEOUT)
        return int(height.height) + 1
    except Exception:
        from qsc.core import chainid
        return chainid.next_block_height()


def _public_get_address_state(ctx, address):
    stub = ctx.obj.get_stub_public_api()
    request = qsc_pb2.GetAddressStateReq(address=parse_qaddress(address))
    response = stub.GetAddressState(request, timeout=CONNECTION_TIMEOUT)
    return AddressState(response.state)


def _select_wallet(ctx, address_or_index):
    try:
        wallet = Wallet(wallet_path=ctx.obj.wallet_path)
        if not wallet.addresses:
            click.echo('This command requires a local wallet')
            return

        if wallet.encrypted:
            secret = click.prompt('The wallet is encrypted. Enter password', hide_input=True)
            wallet.decrypt(secret)

        if address_or_index.isdigit():
            address_or_index = int(address_or_index)
            addr_item = get_item_from_wallet(wallet, address_or_index)
            if addr_item:
                # FIXME: This should only return pk and index
                key = wallet.get_key_by_index(address_or_index)
                return wallet.addresses[address_or_index], key

        elif address_or_index.lower().startswith('q'):
            for i, addr_item in enumerate(wallet.address_items):
                if address_or_index.lower() == addr_item.qaddress.lower():
                    key = wallet.get_key_by_address(wallet.addresses[i])
                    return wallet.addresses[i], key
            click.echo('Source address not found in your wallet', color='yellow')
            quit(1)

        return parse_qaddress(address_or_index), None
    except Exception as e:
        click.echo("Error selecting wallet")
        click.echo(str(e))
        quit(1)


def _quanta_to_shor(x: Decimal, base=Decimal(config.dev.shor_per_quanta)) -> int:
    return int(Decimal(x * base).to_integral_value())


def _parse_dsts_amounts(addresses: str, amounts: str, token_decimals: int = 0, check_multi_sig_address=False):
    """
    'Qaddr1 Qaddr2...' -> [\\xcx3\\xc2, \\xc2d\\xc3]
    '10 10' -> [10e9, 10e9] (in shor)
    :param addresses:
    :param amounts:
    :return:
    """
    addresses_split = [parse_qaddress(addr, check_multi_sig_address) for addr in addresses.split(' ')]

    if token_decimals != 0:
        multiplier = Decimal(10 ** int(token_decimals))
        shor_amounts = [_quanta_to_shor(Decimal(amount), base=multiplier) for amount in amounts.split(' ')]
    else:
        shor_amounts = [_quanta_to_shor(Decimal(amount)) for amount in amounts.split(' ')]

    if len(addresses_split) != len(shor_amounts):
        raise Exception("dsts and amounts should be the same length")

    return addresses_split, shor_amounts


########################
########################
########################
########################

@click.version_option(version=config.dev.version, prog_name='QSC Command Line Interface')
@click.group()
@click.option('--verbose', '-v', default=False, is_flag=True, help='verbose output whenever possible')
@click.option('--host', default='127.0.0.1', help='remote host address             [127.0.0.1]')
@click.option('--port_pub', default=19009, help='remote port number (public api) [19009]')
@click.option('--wallet_dir', default='.', help='local wallet dir', envvar=ENV_qsc_WALLET_DIR)
@click.option('--json', default=False, is_flag=True, help='output in json')
@click.pass_context
def qrl(ctx, verbose, host, port_pub, wallet_dir, json):
    """
    QSC Command Line Interface
    """
    ctx.obj = CLIContext(verbose=verbose,
                         host=host,
                         port_public=port_pub,
                         wallet_dir=wallet_dir,
                         output_json=json)


@qrl.command(name='wallet_ls')
@click.pass_context
def wallet_ls(ctx):
    """
    Lists available wallets
    """
    wallet = Wallet(wallet_path=ctx.obj.wallet_path)
    _print_addresses(ctx, wallet.address_items, ctx.obj.wallet_dir)


@qrl.command(name='address_key_health')
@click.option('--address', type=str, default='', prompt=True, help='address to inspect')
@click.option('--scheme', type=str, default='unknown', help='signature scheme of the key')
@click.option('--num-signatures', type=int, default=None,
              help='signature budget for a stateful scheme (2 ** tree height)')
@click.option('--stateless', is_flag=True, default=False,
              help='the key uses a stateless scheme with no signature budget')
@click.pass_context
def address_key_health(ctx, address, scheme, num_signatures, stateless):
    """
    Reports how many signatures an address can still produce and whether its
    key should be rotated.

    The signature scheme and budget are properties of the key, not of the
    address, so a key that is not described by a built-in scheme is described
    explicitly with --num-signatures or --stateless.
    """
    from qsc.core import key_rotation

    try:
        parsed = parse_qaddress(address)
    except Exception as e:
        click.echo("Invalid address: {}".format(e))
        quit(1)

    if stateless:
        profile = key_rotation.KeyProfile(scheme, None, parsed)
    elif num_signatures is not None:
        profile = key_rotation.KeyProfile(scheme, num_signatures, parsed)
    else:
        click.echo("Describe the key with --num-signatures N or --stateless")
        quit(1)

    try:
        address_state = _public_get_address_state(ctx, address)
        status = key_rotation.ots_status(profile, address_state.ots_bitfield,
                                         ots_counter=getattr(address_state, 'ots_counter', 0))
    except Exception as e:
        click.echo("Could not read the address state: {}".format(e))
        quit(1)

    plan = key_rotation.rotation_plan(status)
    if ctx.obj.output_json:
        print(json.dumps({'status': status, 'rotation': plan}, indent=2, default=str))
        return

    click.echo("Address:    {}".format(status['address']))
    click.echo("Scheme:     {}".format(status['scheme']))
    if status['bounded']:
        click.echo("Budget:     {}".format(status['budget']))
        click.echo("Usable:     {}".format(status['usable']))
        click.echo("Used:       {}".format(status['used']))
        click.echo("Remaining:  {}".format(status['remaining']))
    else:
        click.echo("Remaining:  unbounded")
    click.echo("Status:     {}".format(status['status']))
    for step in plan['steps']:
        click.echo("  - {}".format(step))


@qrl.command(name='wallet_gen')
@click.pass_context
@click.option('--height', default=0,
              help='Ignored; kept for compatibility')
@click.option('--hash_function', type=click.Choice(SIGNATURE_SCHEME_CHOICES), default=_daily_signature_scheme(),
              help='Signature scheme. Critical: slh_dsa_sha2_256s. Daily: ml_dsa_44.')
@click.option('--encrypt', default=False, is_flag=True, help='Encrypts important fields with AES')
def wallet_gen(ctx, height, hash_function, encrypt):
    """
    Generates a new wallet with one address
    """
    wallet = Wallet(wallet_path=ctx.obj.wallet_path)
    if len(wallet.address_items) > 0:
        click.echo("Wallet already exists")
        return

    wallet.add_new_address(height, hash_function)

    _print_addresses(ctx, wallet.address_items, ctx.obj.wallet_path)

    if encrypt:
        secret = click.prompt('Enter password to encrypt wallet with', hide_input=True, confirmation_prompt=True)
        wallet.encrypt(secret)

    wallet.save()


@qrl.command(name='wallet_add')
@click.option('--height', type=int, default=0, prompt=False)
@click.option('--hash_function', type=click.Choice(SIGNATURE_SCHEME_CHOICES), default=_daily_signature_scheme(),
              help='Signature scheme. Critical: slh_dsa_sha2_256s. Daily: ml_dsa_44.')
@click.option('--from-phrase', is_flag=True, default=False,
              help='Import an existing 24-word phrase from a hidden prompt.')
@click.option('--new-phrase', is_flag=True, default=False,
              help='Create a new random 24-word phrase for this address.')
@click.option('--index', type=int, default=0, help='Key index for a phrase-backed address [0].')
@click.pass_context
def wallet_add(ctx, height, hash_function, from_phrase, new_phrase, index):
    """
    Adds an address or generates a new wallet (working directory)
    """
    if from_phrase and new_phrase:
        click.echo('Use only one of --from-phrase and --new-phrase')
        return
    secret = None
    wallet = Wallet(wallet_path=ctx.obj.wallet_path)
    wallet_was_encrypted = wallet.encrypted
    if wallet.encrypted:
        secret = click.prompt('The wallet is encrypted. Enter password', hide_input=True)
        wallet.decrypt(secret)

    phrase = None
    passphrase = ''
    if from_phrase:
        phrase = click.prompt('Please enter your 24-word phrase', hide_input=True)
        passphrase = click.prompt('Enter BIP39 passphrase (leave empty for none)', hide_input=True, default='')
    elif new_phrase:
        phrase = bip39.generate_mnemonic()

    if phrase is not None:
        try:
            scheme = Wallet._resolve_scheme(hash_function)
            key = derive_keypair(phrase, scheme, index, passphrase)
        except ValueError as e:
            click.echo('Invalid phrase or options: %s' % e)
            return

        if not wallet_was_encrypted:
            if not click.confirm('A phrase-backed address requires an encrypted wallet. Encrypt the wallet now?'):
                click.echo('The address was not saved. The phrase was kept in memory only.')
                return
            secret = click.prompt('Enter password to encrypt wallet with', hide_input=True, confirmation_prompt=True)

        if new_phrase:
            click.echo('New recovery phrase (write it down and keep it offline):')
            click.echo(phrase)
            click.echo('Store the phrase with the scheme (%s), index (%d), passphrase (if used), and address.'
                       % (scheme, index))

        wallet.append_key(key)
        _print_addresses(ctx, wallet.address_items, config.user.wallet_dir)
        wallet.encrypt(secret)
        wallet.save()
        return

    wallet.add_new_address(height, hash_function)

    _print_addresses(ctx, wallet.address_items, config.user.wallet_dir)

    if wallet_was_encrypted:
        wallet.encrypt(secret)

    wallet.save()


@qrl.command(name='wallet_recover')
@click.option('--seed-type', type=click.Choice(['hexseed', 'mnemonic']), default='hexseed')
@click.option('--public_key', default=None,
              help='Public key (hex). Required to recover an ML-DSA key, whose public key is not derivable from the secret key.')
@click.option('--hash_function', type=click.Choice(list(SLHDSA_SCHEMES)), default='ml_dsa_44',
              help='Signature scheme for mnemonic recovery [ml_dsa_44].')
@click.option('--index', type=int, default=0, help='Key index for mnemonic recovery [0].')
@click.pass_context
def wallet_recover(ctx, seed_type, public_key, hash_function, index):
    """
    Recovers a wallet from an SLH-DSA or ML-DSA hexseed, or from a BIP39
    24-word phrase with --seed-type mnemonic.
    """
    if seed_type == 'mnemonic':
        phrase = click.prompt('Please enter your 24-word phrase', hide_input=True)
        passphrase = click.prompt('Enter BIP39 passphrase (leave empty for none)', hide_input=True, default='')
        try:
            recovered_stateless = derive_keypair(phrase, hash_function, index, passphrase)
        except ValueError as e:
            click.echo('Invalid phrase or options: %s' % e)
            return

        wallet = Wallet(wallet_path=ctx.obj.wallet_path)
        click.echo('Recovered Wallet Address : %s' % (Wallet._get_Qaddress(recovered_stateless.address),))
        for addr in wallet.address_items:
            if recovered_stateless.qaddress.lower() == addr.qaddress.lower():
                click.echo('Wallet Address is already in the wallet list')
                return

        if not click.confirm('Do you want to save the recovered wallet?'):
            return
        if not wallet.encrypted:
            click.echo('A phrase-backed address requires an encrypted wallet.')
            if not click.confirm('Encrypt the wallet now?'):
                click.echo('The address was not saved. The phrase was kept in memory only.')
                return
            password = click.prompt('Enter password to encrypt wallet with', hide_input=True, confirmation_prompt=True)
            wallet.append_key(recovered_stateless)
            wallet.encrypt(password)
        else:
            password = click.prompt('The wallet is encrypted. Enter password', hide_input=True)
            try:
                wallet.decrypt(password)
            except WalletDecryptionError as e:
                click.echo(str(e))
                return
            wallet.append_key(recovered_stateless)
            wallet.encrypt(password)
        try:
            wallet.save()
        except Exception as e:
            click.echo(str(e))
            return
        click.echo('Done')
        _print_addresses(ctx, wallet.address_items, config.user.wallet_dir)
        return

    seed = click.prompt('Please enter your %s' % (seed_type,))
    seed = seed.lower().strip()

    recovered_stateless = None
    if len(seed) == 2 * SLHDSA_SECRET_KEY_SIZE:
        try:
            recovered_stateless = SLHDSAKey.from_secret_key(bytes.fromhex(seed), 'slh_dsa_sha2_256s')
        except ValueError as e:
            print('Invalid SLH-DSA hexseed: %s' % e)
            return
    elif public_key:
        try:
            pk = bytes.fromhex(public_key.lower().strip())
        except ValueError:
            print('Public key must be a hex string')
            return
        scheme = scheme_from_public_key(pk)
        if scheme is None:
            print('Public key does not match a supported stateless scheme')
            return
        try:
            sk = bytes.fromhex(seed)
        except ValueError:
            print('Hexseed must be a hex string')
            return
        recovered_stateless = SLHDSAKey.from_keys(pk, sk, scheme)
    elif len(seed) in (2 * 2560, 2 * 4032, 2 * 4896):
        print('ML-DSA recovery also requires --public_key <hex>')
        print('(an ML-DSA public key cannot be derived from its secret key)')
        return
    else:
        print('You have entered hexseed of %s characters' % (len(seed),))
        print('Hexseed must be 256 (SLH-DSA) or an ML-DSA length with --public_key.')
        return

    wallet = Wallet(wallet_path=ctx.obj.wallet_path)

    recovered_key = recovered_stateless
    print('Recovered Wallet Address : %s' % (Wallet._get_Qaddress(recovered_key.address),))
    for addr in wallet.address_items:
        if recovered_key.qaddress.lower() == addr.qaddress.lower():
            print('Wallet Address is already in the wallet list')
            return

    if click.confirm('Do you want to save the recovered wallet?'):
        click.echo('Saving...')
        wallet.append_key(recovered_key)
        wallet.save()
        click.echo('Done')
        _print_addresses(ctx, wallet.address_items, config.user.wallet_dir)


@qrl.command(name='wallet_secret')
@click.option('--wallet-idx', default=1, prompt=True)
@click.pass_context
def wallet_secret(ctx, wallet_idx):
    """
    Provides the mnemonic/hexseed of the given address index
    """
    wallet = Wallet(wallet_path=ctx.obj.wallet_path)
    if wallet.encrypted:
        secret = click.prompt('The wallet is encrypted. Enter password', hide_input=True)
        wallet.decrypt(secret)

    address_item = get_item_from_wallet(wallet, wallet_idx)
    if address_item:
        click.echo('Wallet Address  : {}'.format(address_item.qaddress))
        click.echo('Mnemonic        : {}'.format(address_item.mnemonic or '(not available; use hexseed)'))
        click.echo('Hexseed         : {}'.format(address_item.hexseed))
        if address_item.pk:
            click.echo('Public Key      : {}'.format(address_item.pk))


@qrl.command(name='wallet_rm')
@click.option('--wallet-idx', type=int, prompt=True, help='index of address in wallet')
@click.option('--skip-confirmation', default=False, is_flag=True, prompt=False, help='skip the confirmation prompt')
@click.pass_context
def wallet_rm(ctx, wallet_idx, skip_confirmation):
    """
    Removes an address from the wallet using the given address index.

    Warning! Use with caution. Removing an address from the wallet
    will result in loss of access to the address and is not
    reversible unless you have address recovery information.
    Use the wallet_secret command for obtaining the recovery Mnemonic/Hexseed and
    the wallet_recover command for restoring an address.
    """
    wallet = Wallet(wallet_path=ctx.obj.wallet_path)

    address_item = get_item_from_wallet(wallet, wallet_idx)

    if address_item:
        if not skip_confirmation:
            click.echo(
                'You are about to remove address [{0}]: {1} from the wallet.'.format(wallet_idx, address_item.qaddress))
            click.echo(
                'Warning! By continuing, you risk complete loss of access to this address if you do not have a '
                'recovery Mnemonic/Hexseed.')
            click.confirm('Do you want to continue?', abort=True)
        wallet.remove(address_item.qaddress)

        _print_addresses(ctx, wallet.address_items, config.user.wallet_dir)


@qrl.command(name='wallet_encrypt')
@click.pass_context
def wallet_encrypt(ctx):
    wallet = Wallet(wallet_path=ctx.obj.wallet_path)
    click.echo('Encrypting wallet at {}'.format(wallet.wallet_path))

    secret = click.prompt('Enter password', hide_input=True, confirmation_prompt=True)
    wallet.encrypt(secret)
    wallet.save()


@qrl.command(name='wallet_decrypt')
@click.pass_context
def wallet_decrypt(ctx):
    wallet = Wallet(wallet_path=ctx.obj.wallet_path)
    click.echo('Decrypting wallet at {}'.format(wallet.wallet_path))

    secret = click.prompt('Enter password', hide_input=True)

    try:
        wallet.decrypt(secret)
    except WalletDecryptionError as e:
        click.echo(str(e))
        quit(1)
    except Exception as e:
        click.echo(str(e))
        quit(1)

    try:
        wallet.save()
    except Exception as e:
        click.echo(str(e))
        quit(1)


@qrl.command(name='tx_inspect')
@click.option('--txblob', type=str, default='', prompt=True, help='transaction blob')
@click.pass_context
def tx_inspect(ctx, txblob):
    """
    Inspected a transaction blob
    """
    tx = None
    try:
        txbin = parse_hexblob(txblob)
        pbdata = qsc_pb2.Transaction()
        pbdata.ParseFromString(txbin)
        tx = Transaction.from_pbdata(pbdata)
    except Exception:
        click.echo("tx blob is not valid")
        quit(1)

    tmp_json = tx.to_json()
    # FIXME: binary fields are represented in base64. Improve output
    print(tmp_json)


@qrl.command(name='tx_push')
@click.option('--txblob', type=str, default='', help='transaction blob (unsigned)')
@click.pass_context
def tx_push(ctx, txblob):
    """
    Sends a signed transaction blob to a node
    """
    tx = None
    try:
        txbin = parse_hexblob(txblob)
        pbdata = qsc_pb2.Transaction()
        pbdata.ParseFromString(txbin)
        tx = Transaction.from_pbdata(pbdata)
    except Exception:
        click.echo("tx blob is not valid")
        quit(1)

    tmp_json = tx.to_json()
    # FIXME: binary fields are represented in base64. Improve output
    print(tmp_json)
    if len(tx.signature) == 0:
        click.echo('Signature missing')
        quit(1)

    stub = ctx.obj.get_stub_public_api()
    pushTransactionReq = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
    pushTransactionResp = stub.PushTransaction(pushTransactionReq, timeout=CONNECTION_TIMEOUT)
    print(pushTransactionResp.error_code)


@qrl.command(name='tx_message')
@click.option('--src', type=str, default='', prompt=True, help='signer QSC address')
@click.option('--master', type=str, default='', prompt=True, help='master QSC address')
@click.option('--addr_to', type=str, default='', prompt=True, help='QSC Address receiving this message (optional)')
@click.option('--message', type=str, prompt=True, help='Message (max 80 bytes)')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key Index (default: wallet next unused index)')
@click.pass_context
def tx_message(ctx, src, master, addr_to, message, fee, ots_key_index):
    """
    Message Transaction
    """
    try:
        _, src_key = _select_wallet(ctx, src)
        if not src_key:
            click.echo("A local wallet is required to sign the transaction")
            quit(1)

        address_src_pk = src_key.pk

        ots_key_index = _resolve_ots_index(ots_key_index, src_key)

        message = message.encode()
        if addr_to:
            addr_to = parse_qaddress(addr_to, False)
        else:
            addr_to = None

        master_addr = None
        if master:
            master_addr = parse_qaddress(master)
        fee_shor = _quanta_to_shor(fee)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)

    try:
        stub = ctx.obj.get_stub_public_api()
        tx = MessageTransaction.create(message_hash=message,
                                       addr_to=addr_to,
                                       fee=fee_shor,
                                       public_key=address_src_pk,
                                       master_addr=master_addr)
        tx.sign(src_key, height=_node_next_height(ctx))
        _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)

        push_transaction_req = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        push_transaction_resp = stub.PushTransaction(push_transaction_req, timeout=CONNECTION_TIMEOUT)

        print(push_transaction_resp)
    except Exception as e:
        print("Error {}".format(str(e)))


@qrl.command(name='tx_multi_sig_create')
@click.option('--src', type=str, default='', prompt=True, help='source QSC address')
@click.option('--master', type=str, default='', prompt=True, help='master QSC address')
@click.option('--threshold', default=0, prompt=True, help='Threshold')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key Index (default: wallet next unused index)')
@click.pass_context
def tx_multi_sig_create(ctx, src, master, threshold, fee, ots_key_index):
    """
    Creates Multi Sig Create Transaction, that results into the formation of new multi_sig_address if accepted.
    """
    signatories = []
    weights = []
    while True:
        address = click.prompt('Address of Signatory ', default='')
        if address == '':
            break
        weight = int(click.prompt('Weight '))
        signatories.append(parse_qaddress(address))
        weights.append(weight)

    try:
        _, src_key = _select_wallet(ctx, src)
        if not src_key:
            click.echo("A local wallet is required to sign the transaction")
            quit(1)

        address_src_pk = src_key.pk

        ots_key_index = _resolve_ots_index(ots_key_index, src_key)

        master_addr = None
        if master:
            master_addr = parse_qaddress(master)
        # FIXME: This could be problematic. Check
        fee_shor = _quanta_to_shor(fee)

    except KeyboardInterrupt:
        click.echo("Terminated by user")
        quit(1)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)

    try:
        stub = ctx.obj.get_stub_public_api()
        tx = MultiSigCreate.create(signatories=signatories,
                                   weights=weights,
                                   threshold=threshold,
                                   fee=fee_shor,
                                   public_key=address_src_pk,
                                   master_addr=master_addr)

        tx.sign(src_key, height=_node_next_height(ctx))
        _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)

        push_transaction_req = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        push_transaction_resp = stub.PushTransaction(push_transaction_req, timeout=CONNECTION_TIMEOUT)

        click.echo(push_transaction_resp.error_code)
        print('Multi sig Address Q{}'.format(bin2hstr(MultiSigAddressState.generate_multi_sig_address(tx.txhash))))
    except Exception as e:
        print("Error {}".format(str(e)))


@qrl.command(name='tx_multi_sig_spend')
@click.option('--src', type=str, default='', prompt=True, help='signer QSC address')
@click.option('--master', type=str, default='', help='master QSC address')
@click.option('--multi_sig_address', type=str, default='', prompt=True, help='signer Multi Sig Address')
@click.option('--dsts', type=str, prompt=True, help='List of destination addresses')
@click.option('--amounts', type=str, prompt=True, help='List of amounts to transfer (Quanta)')
@click.option('--expiry_block_number', type=int, prompt=True, help='Expiry Blocknumber')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key Index (default: wallet next unused index)')
@click.pass_context
def tx_multi_sig_spend(ctx, src, master, multi_sig_address, dsts, amounts, expiry_block_number, fee, ots_key_index):
    """
    Transfer coins from src to dsts
    """
    address_src_pk = None
    master_addr = None

    addresses_dst = []
    shor_amounts = []
    fee_shor = []

    signing_object = None

    try:
        # Retrieve signing object
        selected_wallet = _select_wallet(ctx, src)
        if selected_wallet is None or len(selected_wallet) != 2:
            click.echo("A wallet was not found")
            quit(1)

        _, src_key = selected_wallet

        if not src_key:
            click.echo("A local wallet is required to sign the transaction")
            quit(1)

        address_src_pk = src_key.pk

        ots_key_index = _resolve_ots_index(ots_key_index, src_key)

        signing_object = src_key

        # Get and validate other inputs
        if master:
            master_addr = parse_qaddress(master)

        addresses_dst, shor_amounts = _parse_dsts_amounts(dsts, amounts, check_multi_sig_address=True)
        fee_shor = _quanta_to_shor(fee)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)
    multi_sig_address = bytes(hstr2bin(multi_sig_address[1:]))
    try:
        # MultiSigSpend transaction
        tx = MultiSigSpend.create(multi_sig_address=multi_sig_address,
                                  addrs_to=addresses_dst,
                                  amounts=shor_amounts,
                                  expiry_block_number=expiry_block_number,
                                  fee=fee_shor,
                                  public_key=address_src_pk,
                                  master_addr=master_addr)

        # Sign transaction
        tx.sign(signing_object, height=_node_next_height(ctx))
        _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)

        if not tx.validate():
            print("It was not possible to validate the signature")
            quit(1)

        print("\nTransaction Blob (signed): \n")
        txblob = tx.pbdata.SerializeToString()
        txblobhex = hexlify(txblob).decode()
        print(txblobhex)

        # Push transaction
        print()
        print("Sending to a QSC Node...")
        stub = ctx.obj.get_stub_public_api()
        push_transaction_req = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        push_transaction_resp = stub.PushTransaction(push_transaction_req, timeout=CONNECTION_TIMEOUT)

        # Print result
        print(push_transaction_resp)
    except Exception as e:
        print("Error {}".format(str(e)))


def base64tohex(data):
    return hexlify(a2b_base64(data))


def tx_unbase64(tx_json_str):
    tx_json = json.loads(tx_json_str)
    tx_json["publicKey"] = base64tohex(tx_json["publicKey"])
    tx_json["signature"] = base64tohex(tx_json["signature"])
    tx_json["transactionHash"] = base64tohex(tx_json["transactionHash"])
    tx_json["transfer"]["addrsTo"] = [base64tohex(v) for v in tx_json["transfer"]["addrsTo"]]
    return json.dumps(tx_json, indent=True, sort_keys=True)


@qrl.command(name='tx_transfer')
@click.option('--src', type=str, default='', prompt=True, help='signer QSC address')
@click.option('--master', type=str, default='', help='master QSC address')
@click.option('--dsts', type=str, prompt=True, help='List of destination addresses')
@click.option('--amounts', type=str, prompt=True, help='List of amounts to transfer (Quanta)')
@click.option('--message_data', type=str, default='', help='Message (Optional)')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key Index (default: wallet next unused index)')
@click.pass_context
def tx_transfer(ctx, src, master, dsts, amounts, message_data, fee, ots_key_index):
    """
    Transfer coins from src to dsts
    """
    address_src_pk = None
    master_addr = None

    addresses_dst = []
    shor_amounts = []
    fee_shor = []

    signing_object = None
    message_data = message_data.encode()

    try:
        # Retrieve signing object
        selected_wallet = _select_wallet(ctx, src)
        if selected_wallet is None or len(selected_wallet) != 2:
            click.echo("A wallet was not found")
            quit(1)

        _, src_key = selected_wallet

        if not src_key:
            click.echo("A local wallet is required to sign the transaction")
            quit(1)

        address_src_pk = src_key.pk

        ots_key_index = _resolve_ots_index(ots_key_index, src_key)

        signing_object = src_key

        # Get and validate other inputs
        if master:
            master_addr = parse_qaddress(master)
        addresses_dst, shor_amounts = _parse_dsts_amounts(dsts, amounts, check_multi_sig_address=True)
        fee_shor = _quanta_to_shor(fee)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)

    try:
        # Create transaction
        tx = TransferTransaction.create(addrs_to=addresses_dst,
                                        amounts=shor_amounts,
                                        message_data=message_data,
                                        fee=fee_shor,
                                        public_key=address_src_pk,
                                        master_addr=master_addr)

        # Sign transaction
        tx.sign(signing_object, height=_node_next_height(ctx))
        _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)

        # Print result
        txjson = tx_unbase64(tx.to_json())
        print(txjson)

        if not tx.validate():
            print("It was not possible to validate the signature")
            quit(1)

        print("\nTransaction Blob (signed): \n")
        txblob = tx.pbdata.SerializeToString()
        txblobhex = hexlify(txblob).decode()
        print(txblobhex)

        # Push transaction
        print("Sending to a QSC Node...")
        stub = ctx.obj.get_stub_public_api()
        push_transaction_req = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        push_transaction_resp = stub.PushTransaction(push_transaction_req, timeout=CONNECTION_TIMEOUT)

        # Print result
        print(push_transaction_resp)
    except Exception as e:
        print("Error {}".format(str(e)))


@qrl.command(name='tx_transfer_all')
@click.option('--src', type=str, default='', prompt=True, help='signer QSC address')
@click.option('--dst', type=str, default='', prompt=True, help='destination QSC address')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.pass_context
def tx_transfer_all(ctx, src, dst, fee):
    """
    Transfer the entire balance of src to dst.

    For a bounded (stateful) key, the top OTS key is always kept in reserve
    (config.user.reserved_ots_keys) and is used only by this command, which
    sweeps everything to a fresh address.
    """
    fee_shor = 0
    amount = 0

    try:
        selected_wallet = _select_wallet(ctx, src)
        if selected_wallet is None or len(selected_wallet) != 2:
            click.echo("A wallet was not found")
            quit(1)

        _, src_key = selected_wallet
        if not src_key:
            click.echo("A local wallet is required to sign the transaction")
            quit(1)

        dst_address = parse_qaddress(dst)
        if dst_address == parse_qaddress(src_key.qaddress):
            click.echo("Cannot sweep an address to itself")
            quit(1)

        fee_shor = _quanta_to_shor(fee)

        balance = _public_get_address_balance(ctx, src_key.qaddress)
        amount = balance - fee_shor
        if amount <= 0:
            click.echo("Balance ({}) is not enough to cover the fee ({})".format(balance, fee_shor))
            quit(1)

        # Reconcile with on-chain OTS usage rather than trusting the local index
        # (a restored/stale wallet would otherwise sign with an already-used key,
        # which leaks the private key). Use the lowest reserved key that is not
        # used on-chain and not below the wallet's local index.
        if not is_slhdsa_key(src_key):
            address_state = _public_get_address_state(ctx, src_key.qaddress)
            sweep_index = AddressState.find_unused_reserved_ots_index(
                address_state.ots_bitfield, src_key.number_signatures, src_key.ots_index)
            if sweep_index is None:
                click.echo("No unused reserved OTS key left for a sweep; address is exhausted")
                quit(1)
            src_key.set_ots_index(sweep_index)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)

    try:
        tx = TransferTransaction.create(addrs_to=[dst_address],
                                        amounts=[amount],
                                        message_data=None,
                                        fee=fee_shor,
                                        public_key=src_key.pk)
        tx.sign(src_key, height=_node_next_height(ctx))
        _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)

        txjson = tx_unbase64(tx.to_json())
        print(txjson)

        if not tx.validate():
            print("It was not possible to validate the signature")
            quit(1)

        print("\nTransaction Blob (signed): \n")
        txblob = tx.pbdata.SerializeToString()
        print(hexlify(txblob).decode())

        print("Sending to a QSC Node...")
        stub = ctx.obj.get_stub_public_api()
        push_transaction_req = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        push_transaction_resp = stub.PushTransaction(push_transaction_req, timeout=CONNECTION_TIMEOUT)

        print(push_transaction_resp)
    except Exception as e:
        print("Error {}".format(str(e)))


@qrl.command(name='tx_token')
@click.option('--src', type=str, default='', prompt=True, help='source QSC address')
@click.option('--master', type=str, default='', prompt=True, help='master QSC address')
@click.option('--symbol', default='', prompt=True, help='Symbol Name')
@click.option('--name', default='', prompt=True, help='Token Name')
@click.option('--owner', default='', prompt=True, help='Owner QSC address')
@click.option('--decimals', default=0, prompt=True, help='decimals')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key Index (default: wallet next unused index)')
@click.pass_context
def tx_token(ctx, src, master, symbol, name, owner, decimals, fee, ots_key_index):
    """
    Create Token Transaction, that results into the formation of new token if accepted.
    """

    initial_balances = []

    if decimals > 19:
        click.echo("The number of decimal cannot exceed 19 under any possible configuration")
        quit(1)

    while True:
        address = click.prompt('Address ', default='')
        if address == '':
            break
        amount = int(click.prompt('Amount ')) * (10 ** int(decimals))
        initial_balances.append(qsc_pb2.AddressAmount(address=parse_qaddress(address),
                                                      amount=amount))

    try:
        _, src_key = _select_wallet(ctx, src)
        if not src_key:
            click.echo("A local wallet is required to sign the transaction")
            quit(1)

        address_src_pk = src_key.pk

        ots_key_index = _resolve_ots_index(ots_key_index, src_key)

        address_owner = parse_qaddress(owner)
        master_addr = None
        if master:
            master_addr = parse_qaddress(master)
        # FIXME: This could be problematic. Check
        fee_shor = _quanta_to_shor(fee)

        if len(name) > config.dev.max_token_name_length:
            raise Exception("Token name must be shorter than {} chars".format(config.dev.max_token_name_length))
        if len(symbol) > config.dev.max_token_symbol_length:
            raise Exception("Token symbol must be shorter than {} chars".format(config.dev.max_token_symbol_length))

    except KeyboardInterrupt:
        click.echo("Terminated by user")
        quit(1)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)

    try:
        stub = ctx.obj.get_stub_public_api()
        tx = TokenTransaction.create(symbol=symbol.encode(),
                                     name=name.encode(),
                                     owner=address_owner,
                                     decimals=decimals,
                                     initial_balances=initial_balances,
                                     fee=fee_shor,
                                     public_key=address_src_pk,
                                     master_addr=master_addr)

        tx.sign(src_key, height=_node_next_height(ctx))
        _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)

        push_transaction_req = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        push_transaction_resp = stub.PushTransaction(push_transaction_req, timeout=CONNECTION_TIMEOUT)

        click.echo(push_transaction_resp.error_code)
    except Exception as e:
        print("Error {}".format(str(e)))


@qrl.command(name='tx_transfertoken')
@click.option('--src', type=str, default='', prompt=True, help='source QSC address')
@click.option('--master', type=str, default='', prompt=True, help='master QSC address')
@click.option('--token_txhash', default='', prompt=True, help='Token Txhash')
@click.option('--dsts', type=str, prompt=True, help='List of destination addresses')
@click.option('--amounts', type=str, prompt=True, help='List of amounts to transfer (Quanta)')
@click.option('--decimals', default=0, prompt=True, help='decimals')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key Index (default: wallet next unused index)')
@click.pass_context
def tx_transfertoken(ctx, src, master, token_txhash, dsts, amounts, decimals, fee, ots_key_index):
    """
    Create Transfer Token Transaction, which moves tokens from src to dst.
    """

    if decimals > 19:
        click.echo("The number of decimal cannot exceed 19 under any configuration")
        quit(1)

    try:
        addresses_dst, shor_amounts = _parse_dsts_amounts(dsts, amounts, token_decimals=decimals)
        bin_token_txhash = parse_hexblob(token_txhash)
        master_addr = None
        if master:
            master_addr = parse_qaddress(master)
        # FIXME: This could be problematic. Check
        fee_shor = _quanta_to_shor(fee)

        _, src_key = _select_wallet(ctx, src)
        if not src_key:
            click.echo("A local wallet is required to sign the transaction")
            quit(1)

        address_src_pk = src_key.pk

        ots_key_index = _resolve_ots_index(ots_key_index, src_key)

    except KeyboardInterrupt:
        click.echo("Terminated by user")
        quit(1)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)

    try:
        stub = ctx.obj.get_stub_public_api()
        tx = TransferTokenTransaction.create(token_txhash=bin_token_txhash,
                                             addrs_to=addresses_dst,
                                             amounts=shor_amounts,
                                             fee=fee_shor,
                                             public_key=address_src_pk,
                                             master_addr=master_addr)
        tx.sign(src_key, height=_node_next_height(ctx))
        _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)

        push_transaction_req = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        push_transaction_resp = stub.PushTransaction(push_transaction_req, timeout=CONNECTION_TIMEOUT)

        click.echo(push_transaction_resp.error_code)
    except Exception as e:
        print("Error {}".format(str(e)))


@qrl.command(name='slave_tx_generate')
@click.option('--src', type=str, default='', prompt=True, help='source address or index')
@click.option('--master', type=str, default='', prompt=True, help='master QSC address')
@click.option('--number_of_slaves', default=0, type=int, prompt=True, help='Number of slaves addresses')
@click.option('--access_type', default=0, type=int, prompt=True, help='0 - All Permission, 1 - Only Mining Permission')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee (Quanta)')
@click.option('--pk', default=0, prompt=False, help='public key (when local wallet is missing)')
@click.option('--ots_key_index', type=int, default=None, prompt=False, help='OTS index (default: wallet next unused index)')
@click.pass_context
def slave_tx_generate(ctx, src, master, number_of_slaves, access_type, fee, pk, ots_key_index):
    """
    Generates Slave Transaction for the wallet
    """
    try:
        _, src_key = _select_wallet(ctx, src)

        ots_key_index = _resolve_ots_index(ots_key_index, src_key)

        if src_key:
            address_src_pk = src_key.pk
        else:
            address_src_pk = pk.encode()

        master_addr = None
        if master:
            master_addr = parse_qaddress(master)
        fee_shor = _quanta_to_shor(fee)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)

    slave_pks = []
    access_types = []
    slave_seeds = []
    if number_of_slaves > 100:
        click.echo("Error: Max Limit for the number of slaves is 100")
        quit(1)

    raise click.ClickException("Slave keys are no longer supported")

    try:
        tx = SlaveTransaction.create(slave_pks=slave_pks,
                                     access_types=access_types,
                                     fee=fee_shor,
                                     public_key=address_src_pk,
                                     master_addr=master_addr)
        tx.sign(src_key, height=_node_next_height(ctx))
        _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)
        with open('slaves.json', 'w') as f:
            json.dump([bin2hstr(src_key.address), slave_seeds, tx.to_json()], f)
        click.echo('Successfully created slaves.json')
        click.echo('Move slaves.json file from current directory to the mining node inside ~/.qsc/')
    except Exception as e:
        click.echo("Unhandled error: {}".format(str(e)))
        quit(1)


def _push_stake_transaction(ctx, tx, src_key):
    tx.sign(src_key, height=_node_next_height(ctx))
    _persist_ots_index(ctx, src_key.qaddress, src_key.ots_index)
    if not tx.validate():
        click.echo("It was not possible to validate the signature")
        quit(1)
    stub = ctx.obj.get_stub_public_api()
    request = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
    response = stub.PushTransaction(request, timeout=CONNECTION_TIMEOUT)
    print(response)
    return response


def _create_stake_transaction(ctx, src, amount, fee, ots_key_index, tx_class):
    selected_wallet = _select_wallet(ctx, src)
    if selected_wallet is None or len(selected_wallet) != 2:
        click.echo("A wallet was not found")
        quit(1)
    _, src_key = selected_wallet
    if not src_key:
        click.echo("A local wallet is required to sign the transaction")
        quit(1)
    amount_shor = _quanta_to_shor(amount)
    fee_shor = _quanta_to_shor(fee)
    if amount_shor <= 0:
        click.echo("Amount must be positive")
        quit(1)
    _resolve_ots_index(ots_key_index, src_key)
    address_state = _public_get_address_state(ctx, src_key.qaddress)
    if tx_class is StakeTransaction:
        stub = ctx.obj.get_stub_public_api()
        request = qsc_pb2.GetAddressStateReq(address=parse_qaddress(src_key.qaddress))
        optimized = stub.GetOptimizedAddressState(request, timeout=CONNECTION_TIMEOUT)
        pending_flush = optimized.state.pending_reward
        tx = tx_class.create(src_key.pk, amount_shor, fee_shor, pending_flush=pending_flush)
    else:
        tx = tx_class.create(src_key.pk, amount_shor, fee_shor)
    tx._data.nonce = address_state.nonce + 1
    return tx, src_key


@qrl.command(name='tx_stake')
@click.option('--src', type=str, default='', prompt=True, help='validator QSC address')
@click.option('--amount', type=Decimal, prompt=True, help='amount to bond in Quanta')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key index (default: wallet next unused index)')
@click.pass_context
def tx_stake(ctx, src, amount, fee, ots_key_index):
    """Bond QSC for finality stake."""
    try:
        tx, src_key = _create_stake_transaction(ctx, src, amount, fee, ots_key_index,
                                                 StakeTransaction)
        _push_stake_transaction(ctx, tx, src_key)
    except Exception as exc:
        click.echo("Error {}".format(exc))


@qrl.command(name='tx_unstake')
@click.option('--src', type=str, default='', prompt=True, help='validator QSC address')
@click.option('--amount', type=Decimal, prompt=True, help='amount to unbond in Quanta')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key index (default: wallet next unused index)')
@click.pass_context
def tx_unstake(ctx, src, amount, fee, ots_key_index):
    """Start the unbonding period for bonded QSC."""
    try:
        tx, src_key = _create_stake_transaction(ctx, src, amount, fee, ots_key_index,
                                                 UnstakeTransaction)
        _push_stake_transaction(ctx, tx, src_key)
    except Exception as exc:
        click.echo("Error {}".format(exc))


@qrl.command(name='tx_withdraw_stake')
@click.option('--src', type=str, default='', prompt=True, help='validator QSC address')
@click.option('--amount', type=Decimal, prompt=True, help='unbonded amount to withdraw in Quanta')
@click.option('--fee', type=Decimal, default=0.0, prompt=True, help='fee in Quanta')
@click.option('--ots_key_index', type=int, default=None, help='OTS key index (default: wallet next unused index)')
@click.pass_context
def tx_withdraw_stake(ctx, src, amount, fee, ots_key_index):
    """Withdraw unbonded QSC after the unbonding height."""
    try:
        tx, src_key = _create_stake_transaction(ctx, src, amount, fee, ots_key_index,
                                                 WithdrawStakeTransaction)
        _push_stake_transaction(ctx, tx, src_key)
    except Exception as exc:
        click.echo("Error {}".format(exc))


@qrl.command(name='tx_register_validator')
@click.option('--proposer-key', type=str, required=True,
              help='path to the proposer key JSON (pos-*.json)')
@click.option('--key-id', type=str, default='',
              help='signer name in the registry; default: the key_id in the key file')
@click.option('--fee', type=Decimal, default=0.0, help='fee in Quanta')
@click.option('--attester', is_flag=True, default=False,
              help='join the bond-free attester tier instead of the bonded set')
@click.option('--ip', default='',
              help='public P2P address this node claims; one IP backs one node')
@click.pass_context
def tx_register_validator(ctx, proposer_key, key_id, fee, attester, ip):
    """Register this key in the on-chain registry, as proposer or attester."""
    try:
        ip_bytes = b''
        if ip:
            import ipaddress

            ip_bytes = ipaddress.ip_address(ip).packed
        with open(proposer_key) as key_file:
            key_data = json.load(key_file)
        algorithm = key_data['algorithm']
        public_key = bytes.fromhex(key_data['public_key'])
        secret_key = bytes.fromhex(key_data['secret_key'])
        address = address_from_pk(public_key)
        key_id = ((key_id or '').strip()
                  or str(key_data.get('key_id') or '').strip()
                  or 'validator-' + address.hex()[:10])

        # An attester posts no bond and needs no balance, so the key may belong
        # to an address that has never held a coin.
        tx = RegisterValidatorTransaction.create(public_key, algorithm, key_id,
                                                 _quanta_to_shor(fee),
                                                 attester_only=attester, ip=ip_bytes)
        stub = ctx.obj.get_stub_public_api()
        request = qsc_pb2.GetAddressStateReq(address=address)
        optimized = stub.GetOptimizedAddressState(request, timeout=CONNECTION_TIMEOUT)
        tx._data.nonce = optimized.state.nonce + 1

        key = SLHDSAKey.from_keys(public_key, secret_key, algorithm)
        tx.sign(key, height=_node_next_height(ctx))
        if not tx.validate():
            click.echo("It was not possible to validate the signature")
            quit(1)
        push_request = qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata)
        response = stub.PushTransaction(push_request, timeout=CONNECTION_TIMEOUT)
        print(response)
    except Exception as exc:
        click.echo("Error {}".format(exc))



@qrl.command(name='token_list')
@click.option('--owner', default='', prompt=True, help='source QSC address')
@click.pass_context
def token_list(ctx, owner):
    """
    Fetch the list of tokens owned by an address.
    """
    try:
        owner_address = parse_qaddress(owner)
    except Exception as e:
        click.echo("Error validating arguments: {}".format(e))
        quit(1)

    try:
        stub = ctx.obj.get_stub_public_api()
        address_state_req = qsc_pb2.GetAddressStateReq(address=owner_address)
        address_state_resp = stub.GetAddressState(address_state_req, timeout=CONNECTION_TIMEOUT)

        for token_hash in address_state_resp.state.tokens:
            get_object_req = qsc_pb2.GetObjectReq(query=bytes(hstr2bin(token_hash)))
            get_object_resp = stub.GetObject(get_object_req, timeout=CONNECTION_TIMEOUT)

            click.echo('Hash: %s' % (token_hash,))
            click.echo('Symbol: %s' % (get_object_resp.transaction.tx.token.symbol.decode(),))
            click.echo('Name: %s' % (get_object_resp.transaction.tx.token.name.decode(),))
            click.echo('Balance: %s' % (address_state_resp.state.tokens[token_hash],))

    except Exception as e:
        print("Error {}".format(str(e)))


@qrl.command(name='state')
@click.pass_context
def state(ctx):
    """
    Shows Information about a Node's State
    """
    stub = ctx.obj.get_stub_public_api()
    nodeStateResp = stub.GetNodeState(qsc_pb2.GetNodeStateReq())

    hstr_block_last_hash = bin2hstr(nodeStateResp.info.block_last_hash).encode()
    if ctx.obj.output_json:
        jsonMessage = MessageToDict(nodeStateResp)
        jsonMessage['info']['blockLastHash'] = hstr_block_last_hash
        click.echo(json.dumps(jsonMessage, indent=2, sort_keys=True))
    else:
        nodeStateResp.info.block_last_hash = hstr_block_last_hash
        click.echo(nodeStateResp)


def main():
    qrl()


if __name__ == '__main__':
    main()
