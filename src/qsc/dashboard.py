# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Read-only explorer-style HTML dashboard for QSC node testing."""
import argparse
import html
import hmac
import os
import secrets
from urllib.parse import quote
from datetime import datetime, timezone
from pathlib import Path

import grpc
from flask import Flask, jsonify, redirect, request
from waitress import serve

from qsc.core.Wallet import Wallet
from qsc.core.state_commitment import account_primary_from_value
from qsc.generated import qsc_pb2, qsc_pb2_grpc

STYLE = """
:root{--bg:#080d1a;--panel:#0f172a;--line:#22304d;--text:#e6edf7;--muted:#8ca0bd;--blue:#4ea1ff;--green:#35d07f;--red:#ff6b7a;--amber:#f7b955}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(900px 500px at 10% -10%,#12335f55,transparent),radial-gradient(700px 400px at 100% 0%,#3d1d6b44,transparent),var(--bg);color:var(--text);font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;min-height:100vh}
a{color:var(--blue)}.shell{max-width:1320px;margin:0 auto;padding:28px 24px 40px}
.topbar{display:flex;justify-content:space-between;align-items:center;gap:20px;padding-bottom:22px;border-bottom:1px solid var(--line)}
.brand{display:flex;align-items:center;gap:13px}.mark{display:grid;place-items:center;width:42px;height:42px;border-radius:12px;background:linear-gradient(135deg,#2563eb,#7c3aed);box-shadow:0 0 24px #2563eb66;font-weight:800;font-size:1.25rem}
.brand h1{margin:0;font-size:1.15rem;letter-spacing:.2px}.brand p{margin:2px 0 0;color:var(--muted);font-size:.78rem}
.nav{display:flex;align-items:center;gap:20px}.links{display:flex;gap:14px;font-size:.8rem}.links a{text-decoration:none;color:var(--muted);padding:5px 0}.links a.active{color:var(--text);font-weight:700;border-bottom:2px solid var(--blue)}
.pill{display:inline-flex;align-items:center;gap:7px;padding:6px 11px;border:1px solid var(--line);border-radius:999px;background:#ffffff08;color:var(--muted);font-size:.75rem}
.dot{width:7px;height:7px;border-radius:50%;background:var(--green);box-shadow:0 0 8px var(--green)}.dot.bad{background:var(--red);box-shadow:0 0 8px var(--red)}
.hero{display:grid;grid-template-columns:1.4fr 1fr;gap:18px;margin:24px 0}.hero-card,.panel{background:linear-gradient(180deg,#ffffff09,#ffffff03);border:1px solid var(--line);border-radius:16px;box-shadow:0 12px 35px #00000025}
.hero-card{padding:22px;display:flex;justify-content:space-between;align-items:center;gap:18px}.eyebrow{color:var(--muted);font-size:.72rem;text-transform:uppercase;letter-spacing:.12em;margin-bottom:8px}.hero h2{margin:0;font-size:1.55rem}.sub{margin:7px 0 0;color:var(--muted);font-size:.82rem;word-break:break-word}
.state{font-size:.8rem;font-weight:700;padding:8px 12px;border-radius:999px;border:1px solid #35d07f55;background:#35d07f12;color:var(--green);white-space:nowrap}.state.bad{color:var(--red);border-color:#ff6b7a55;background:#ff6b7a12}
.mini{padding:20px}.mini .row{display:flex;justify-content:space-between;padding:9px 0;border-bottom:1px solid #ffffff0c;font-size:.83rem}.mini .row:last-child{border:0}.mini span:first-child{color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:18px 0}.metric{padding:17px 18px;background:var(--panel);border:1px solid var(--line);border-radius:14px}.metric .label{color:var(--muted);font-size:.7rem;text-transform:uppercase;letter-spacing:.09em}.metric .value{font-size:1.45rem;font-weight:700;margin-top:7px;overflow-wrap:anywhere}.metric .hint{color:var(--muted);font-size:.72rem;margin-top:4px}.hash{font-size:.72rem!important;font-weight:500!important;line-height:1.4}
.charts{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:18px}.chart{padding:17px 18px;background:var(--panel);border:1px solid var(--line);border-radius:14px}.chart-head{display:flex;justify-content:space-between;align-items:baseline;gap:10px}.chart h2{font-size:.8rem;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:0}.chart strong{font-size:.9rem}.chart svg{width:100%;height:128px;display:block;margin-top:12px;background:linear-gradient(#ffffff06 1px,transparent 1px);background-size:100% 32px;border-radius:6px}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden;margin-top:18px}th,td{padding:12px 16px;border-bottom:1px solid #ffffff0c;text-align:left;font-size:.82rem}th{color:var(--muted);font-size:.7rem;text-transform:uppercase;letter-spacing:.08em;background:#ffffff05}tr:last-child td{border:0}td:first-child{color:var(--muted)}
.banner{border:1px solid #ff6b7a55;background:#ff6b7a10;color:#ffb3bc;padding:12px 14px;border-radius:12px;margin:18px 0;font-size:.84rem}.muted{color:var(--muted)}.empty{padding:24px;color:var(--muted);font-size:.84rem}.footer{display:flex;justify-content:space-between;gap:20px;color:var(--muted);font-size:.72rem;margin-top:24px}
form.lookup{display:flex;gap:10px;margin:18px 0}form.lookup input{background:var(--panel);border:1px solid var(--line);color:var(--text);border-radius:10px;padding:10px 12px;min-width:360px}form.lookup button{background:var(--blue);color:#031326;border:0;border-radius:10px;padding:10px 16px;font-weight:700}
@media(max-width:1000px){.grid{grid-template-columns:repeat(2,1fr)}.hero{grid-template-columns:1fr}.charts{grid-template-columns:1fr}}
@media(max-width:620px){.shell{padding:18px 14px}.grid{grid-template-columns:1fr 1fr}.links{display:none}.topbar{align-items:flex-start}.metric .value{font-size:1.2rem}form.lookup input{min-width:0;flex:1}}
"""

CREATE_SCHEMES = ('ml_dsa_44', 'slh_dsa_sha2_256s', 'xmss_mt')

TABS = (('status', '/', 'Status'), ('blocks', '/blocks', 'Blocks'),
        ('transactions', '/transactions', 'Transactions'),
        ('unconfirmed', '/unconfirmed', 'Unconfirmed'),
        ('richlist', '/richlist', 'Rich list'), ('peers', '/peers', 'Peers'),
        ('wallet', '/wallet', 'Wallet'))


def _escape(value):
    return html.escape(str(value))


def _layout(active, refresh, body):
    refresh_meta = ('<meta http-equiv="refresh" content="%d">' % refresh
                    if refresh > 0 else '')
    links = ''.join(
        '<a class="%s" href="%s">%s</a>' % ('active' if key == active else '', href, label)
        for key, href, label in TABS)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '%s<meta name="viewport" '
            'content="width=device-width, initial-scale=1"><title>QSC node status</title>'
            '<style>%s</style></head><body><div class="shell"><header class="topbar">'
            '<div class="brand"><div class="mark">Q</div><div><h1>QSC node</h1>'
            '<p>Quantum Safe Coin · network status</p></div></div>'
            '<div class="nav"><div class="links">%s</div></div></header>%s'
            '<footer class="footer"><span>QSC read-only status dashboard</span>'
            '<span>Refresh %ds</span></footer></div></body></html>' %
            (refresh_meta, STYLE, links, body, refresh))


def _table(headers, rows, empty='No data'):
    if not rows:
        return '<div class="panel empty">%s</div>' % _escape(empty)
    head = ''.join('<th>%s</th>' % _escape(value) for value in headers)
    body = ''.join('<tr>%s</tr>' % ''.join('<td>%s</td>' % cell for cell in row)
                   for row in rows)
    return '<table><tr>%s</tr>%s</table>' % (head, body)


def _sparkline(values, width=600, height=110):
    numbers = []
    for value in values:
        try:
            numbers.append(float(value))
        except (TypeError, ValueError):
            numbers.append(0.0)
    if len(numbers) < 2:
        return ''
    low, high = min(numbers), max(numbers)
    span = high - low or 1.0
    return ' '.join('%.1f,%.1f' % (index * width / (len(numbers) - 1),
                                   height - (value - low) / span * height)
                    for index, value in enumerate(numbers))


def _hash_rate(value):
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return '-'
    for suffix in ('H/s', 'kH/s', 'MH/s', 'GH/s', 'TH/s'):
        if abs(rate) < 1000 or suffix == 'TH/s':
            return '%.2f %s' % (rate, suffix)
        rate /= 1000
    return '-'


def _qrl(value):
    try:
        return '%.4f QRL' % (int(value) / 1e9)
    except (TypeError, ValueError):
        return str(value)


def _hex(value):
    return bytes(value).hex()


def fetch_stats(stub):
    info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=3).info
    stats = stub.GetStats(qsc_pb2.GetStatsReq(include_timeseries=True), timeout=3)
    chain = stub.GetChainStats(qsc_pb2.GetChainStatsReq(), timeout=3)
    cert = stub.GetFinalityCertificate(qsc_pb2.GetFinalityCertificateReq(), timeout=3)
    state = qsc_pb2.NodeInfo.State.Name(info.state)
    series = list(stats.block_timeseries)[-120:]
    last = series[-1] if series else None
    finalized = max(info.finalized_height, cert.finalized_height)
    return {
        'updated': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC'),
        'version': info.version, 'network_id': info.network_id, 'state': state,
        'synced': info.state == qsc_pb2.NodeInfo.SYNCED,
        'height': info.block_height, 'finalized_height': finalized,
        'finality_lag': max(0, info.block_height - finalized),
        'connections': info.num_connections, 'known_peers': info.num_known_peers,
        'uptime': '%ds' % info.uptime, 'block_reward': _qrl(stats.block_last_reward),
        'base_fee': info.base_fee, 'tx_pool': 'n/a', 'state_size': chain.state_size_mb + ' MB',
        'difficulty': last.difficulty if last is not None else '-',
        'hash_rate': _hash_rate(last.hash_power) if last is not None else '-',
        'last_block_hash': _hex(info.block_last_hash) if info.block_last_hash else '-',
        'height_points': _sparkline([p.number for p in series]),
        'difficulty_points': _sparkline([p.difficulty for p in series]),
        'hash_points': _sparkline([p.hash_power for p in series]),
        'time_points': _sparkline([p.time_movavg or p.time_last for p in series]),
        'block_time_mean': stats.block_time_mean, 'block_time_sd': stats.block_time_sd,
        'total_supply': '%.4f QRL' % float(stats.coins_total_supply),
        'emitted': _qrl(stats.coins_emitted), 'epoch': stats.epoch,
        'network_uptime': stats.uptime_network, 'error': '',
    }


def _status_body(data):
    if data['error']:
        banner = '<div class="banner">%s</div>' % _escape(data['error'])
    else:
        banner = ''
    charts = ''
    if data['height_points']:
        for title, value, points, color in (
                ('Height', data['height'], data['height_points'], '#4ea1ff'),
                ('Difficulty', data['difficulty'], data['difficulty_points'], '#b18cff'),
                ('Hash rate', data['hash_rate'], data['hash_points'], '#35d07f'),
                ('Block time', '%ss avg' % data['block_time_mean'], data['time_points'], '#f7b955')):
            charts += ('<div class="chart"><div class="chart-head"><h2>%s</h2>'
                       '<strong>%s</strong></div><svg viewBox="0 0 600 120" '
                       'preserveAspectRatio="none"><polyline fill="none" stroke="%s" '
                       'stroke-width="2.4" points="%s"/></svg></div>' %
                       (_escape(title), _escape(value), color, points))
    else:
        charts = '<div class="chart empty" style="grid-column:1/-1">No block timeseries yet.</div>'
    cards = (
        ('Height', data['height'], 'mainchain tip'),
        ('Finalized', data['finalized_height'], 'signed / quorum'),
        ('Difficulty', data['difficulty'], 'current target'),
        ('Network hash rate', data['hash_rate'], 'estimated'),
        ('Block reward', data['block_reward'], 'last block'),
        ('Base fee', data['base_fee'], 'shor / byte'),
        ('Peers', data['connections'], '%s known' % data['known_peers']),
        ('State size', data['state_size'], 'LevelDB'),
        ('Total supply', data['total_supply'], 'cap'),
        ('Emitted', data['emitted'], 'mining + genesis'),
        ('Epoch', data['epoch'], 'network uptime %ss' % data['network_uptime']),
    )
    card_html = ''.join('<div class="metric"><div class="label">%s</div>'
                        '<div class="value">%s</div><div class="hint">%s</div></div>' %
                        tuple(_escape(item) for item in card) for card in cards)
    card_html += ('<div class="metric"><div class="label">Last block</div>'
                  '<div class="value hash">%s</div></div>' % _escape(data['last_block_hash']))
    return banner + (
        '<section class="hero"><div class="hero-card"><div><div class="eyebrow">Network</div>'
        '<h2>%s</h2><p class="sub">%s · updated %s</p></div><div class="state %s">%s</div></div>'
        '<div class="hero-card mini"><div style="width:100%%">'
        '<div class="row"><span>Height</span><b>#%s</b></div>'
        '<div class="row"><span>Finalized</span><b>#%s</b></div>'
        '<div class="row"><span>Finality lag</span><b>%s blocks</b></div>'
        '<div class="row"><span>Peers</span><b>%s connected / %s known</b></div>'
        '<div class="row"><span>Uptime</span><b>%s</b></div></div></div></section>'
        '<section class="grid">%s</section><section class="charts">%s</section>'
        '<table><tr><th>Metric</th><th>Value</th></tr>'
        '<tr><td>Block time mean</td><td>%ss</td></tr>'
        '<tr><td>Block time deviation</td><td>%ss</td></tr>'
        '<tr><td>Last block hash</td><td class="hash">%s</td></tr></table>' % (
            _escape(data['network_id']), _escape(data['version']), _escape(data['updated']),
            '' if data['synced'] else 'bad', _escape(data['state']), data['height'],
            data['finalized_height'], data['finality_lag'], data['connections'],
            data['known_peers'], _escape(data['uptime']), card_html, charts,
            data['block_time_mean'], data['block_time_sd'], _escape(data['last_block_hash'])))


def fetch_blocks(stub, quantity=30):
    response = stub.GetLatestData(qsc_pb2.GetLatestDataReq(
        filter=qsc_pb2.GetLatestDataReq.BLOCKHEADERS, quantity=quantity), timeout=5)
    rows = []
    for block in response.blockheaders:
        header = block.header
        tx_count = sum(block.transaction_count.count.values())
        rows.append((_escape(header.block_number), _escape(_hex(header.hash_header)),
                     _escape(datetime.fromtimestamp(header.timestamp_seconds, timezone.utc)
                             .strftime('%Y-%m-%d %H:%M:%S')), _escape(tx_count)))
    return rows


def _tx_rows(stub, confirmed, quantity=30):
    response = stub.GetLatestData(qsc_pb2.GetLatestDataReq(
        filter=(qsc_pb2.GetLatestDataReq.TRANSACTIONS if confirmed else
                qsc_pb2.GetLatestDataReq.TRANSACTIONS_UNCONFIRMED),
        quantity=quantity), timeout=5)
    items = response.transactions if confirmed else response.transactions_unconfirmed
    rows = []
    for item in items:
        tx = item.tx
        height = item.header.block_number if item.header is not None else 'pending'
        tx_type = tx.WhichOneof('transactionType') or '-'
        rows.append((_escape(height), _escape(tx_type),
                     _escape(_hex(tx.transaction_hash)), _escape(_hex(item.addr_from)),
                     _escape(_qrl(tx.fee)), _escape(item.size)))
    return rows


def fetch_peers(stub):
    known = stub.GetKnownPeers(qsc_pb2.GetKnownPeersReq(), timeout=5)
    stats = stub.GetPeersStat(qsc_pb2.GetPeersStatReq(), timeout=5)
    stat_by_ip = {bytes(item.peer_ip): item for item in stats.peers_stat}
    rows = []
    for peer in known.known_peers:
        ip_text = str(peer.ip)
        host_text = ip_text.rsplit(':', 1)[0]
        stat = stat_by_ip.get(host_text.encode())
        if stat is None:
            rows.append((_escape(peer.ip), '-', '-', '-'))
        else:
            state = stat.node_chain_state
            rows.append((_escape(peer.ip), _escape(state.block_number),
                         _escape(_hex(state.header_hash)), _escape(state.version)))
    return rows


def _decode_address(text):
    text = text.strip()
    if text.lower().startswith('q'):
        text = text[1:]
    address = bytes.fromhex(text)
    if len(address) not in (32, 64):
        raise ValueError('address must be 32 or 64 bytes')
    return address


def fetch_wallet(stub, address_text):
    address = _decode_address(address_text)
    state = stub.GetOptimizedAddressState(
        qsc_pb2.GetAddressStateReq(address=address), timeout=5).state
    return {
        'address': 'q' + address.hex(),
        'balance': _qrl(state.balance),
        'nonce': state.nonce,
        'staked': _qrl(state.staked_balance),
        'unbonding': _qrl(state.unbonding_balance),
        'unbonding_height': state.unbonding_height,
        'tx_count': state.transaction_hash_count,
    }


def fetch_richlist(stub, limit=100, max_accounts=5000):
    after = b''
    accounts = []
    while len(accounts) < max_accounts:
        page = stub.GetStateSnapshot(
            qsc_pb2.GetStateSnapshotReq(after=after, limit=1000), timeout=10)
        for item in page.accounts:
            try:
                primary = account_primary_from_value(bytes(item.value), bytes(item.address))
                if primary is None:
                    continue
                state = qsc_pb2.OptimizedAddressState()
                try:
                    state.ParseFromString(primary)
                except Exception:
                    state = qsc_pb2.MultiSigAddressState()
                    state.ParseFromString(primary)
                accounts.append((int(state.balance), bytes(item.address).hex()))
            except Exception:
                continue
        if page.done:
            break
        if not page.next_after:
            break
        after = bytes(page.next_after)
    accounts.sort(reverse=True)
    return [('q' + address, _qrl(balance)) for balance, address in accounts[:limit]]


def create_app(stub, refresh_seconds=5, wallet_dir=None, allow_wallet_create=False):
    app = Flask(__name__)
    csrf_token = secrets.token_urlsafe(32)
    wallet_dir = Path(wallet_dir or os.path.expanduser('~/.qsc-dashboard-wallets'))
    wallet_path = wallet_dir / 'wallet.json'

    @app.route('/')
    def index():
        try:
            data = fetch_stats(stub)
        except Exception as exc:
            data = {'error': 'RPC unavailable: %s' % exc, 'state': 'ERROR', 'synced': False,
                    'network_id': '-', 'version': '-', 'height': '-', 'finalized_height': '-',
                    'finality_lag': '-', 'connections': '-', 'known_peers': '-', 'uptime': '-',
                    'block_reward': '-', 'base_fee': '-', 'tx_pool': '-', 'state_size': '-',
                    'difficulty': '-', 'hash_rate': '-', 'last_block_hash': '-',
                    'height_points': '', 'difficulty_points': '', 'hash_points': '',
                    'time_points': '', 'updated': '-', 'block_time_mean': '-',
                    'block_time_sd': '-', 'total_supply': '-', 'emitted': '-', 'epoch': '-',
                    'network_uptime': '-'}
        return _layout('status', refresh_seconds, _status_body(data))

    @app.route('/api/stats')
    def api_stats():
        try:
            return jsonify(fetch_stats(stub))
        except Exception as exc:
            return jsonify({'error': str(exc)}), 503

    @app.route('/blocks')
    def blocks():
        try:
            body = '<h2>Blocks</h2>' + _table(
                ('Height', 'Hash', 'Timestamp', 'Txs'), fetch_blocks(stub))
        except Exception as exc:
            body = '<div class="banner">%s</div>' % _escape(exc)
        return _layout('blocks', refresh_seconds, body)

    @app.route('/transactions')
    def transactions():
        try:
            body = '<h2>Transactions</h2>' + _table(
                ('Height', 'Type', 'Hash', 'From', 'Fee', 'Size'),
                _tx_rows(stub, confirmed=True))
        except Exception as exc:
            body = '<div class="banner">%s</div>' % _escape(exc)
        return _layout('transactions', refresh_seconds, body)

    @app.route('/unconfirmed')
    def unconfirmed():
        try:
            body = '<h2>Unconfirmed transactions</h2>' + _table(
                ('Height', 'Type', 'Hash', 'From', 'Fee', 'Size'),
                _tx_rows(stub, confirmed=False))
        except Exception as exc:
            body = '<div class="banner">%s</div>' % _escape(exc)
        return _layout('unconfirmed', refresh_seconds, body)

    @app.route('/peers')
    def peers():
        try:
            body = '<h2>Peers</h2>' + _table(
                ('IP', 'Height', 'Last block', 'Version'), fetch_peers(stub))
        except Exception as exc:
            body = '<div class="banner">%s</div>' % _escape(exc)
        return _layout('peers', refresh_seconds, body)

    @app.route('/richlist')
    def richlist():
        try:
            body = '<h2>Rich list</h2>' + _table(
                ('Rank', 'Address', 'Balance'), [
                    (index + 1, _escape(address), _escape(balance))
                    for index, (address, balance) in enumerate(fetch_richlist(stub))])
        except Exception as exc:
            body = '<div class="banner">%s</div>' % _escape(exc)
        return _layout('richlist', refresh_seconds, body)

    @app.route('/wallet')
    def wallet():
        address = request.args.get('address', '')
        created = request.args.get('created', '')
        body = ('<h2>Wallet lookup</h2><form class="lookup" method="get">'
                '<input name="address" placeholder="Q address or hex" value="%s">'
                '<button>Look up</button></form>' % _escape(address))
        if created:
            body = ('<div class="banner">Wallet created: %s<br>File: %s</div>'
                    % (_escape(created), _escape(wallet_dir / 'wallet.json'))) + body
        if address:
            try:
                info = fetch_wallet(stub, address)
                body += _table(('Field', 'Value'), [
                    ('Address', _escape(info['address'])),
                    ('Balance', _escape(info['balance'])),
                    ('Nonce', _escape(info['nonce'])),
                    ('Staked', _escape(info['staked'])),
                    ('Unbonding', _escape(info['unbonding'])),
                    ('Unbonding height', _escape(info['unbonding_height'])),
                    ('Transaction count', _escape(info['tx_count'])),
                ])
            except Exception as exc:
                body += '<div class="banner">%s</div>' % _escape(exc)

        if allow_wallet_create and wallet_path.exists():
            body += ('<div class="banner">A wallet already exists at %s.</div>'
                     % _escape(wallet_path))
        elif allow_wallet_create:
            body += ('<h2>Create wallet</h2>'
                     '<form class="lookup" method="post" action="/wallet/create">'
                     '<input type="hidden" name="csrf" value="%s">'
                     '<select name="scheme">%s</select>'
                     '<input type="password" name="passphrase" placeholder="Optional passphrase">'
                     '<button>Create wallet</button></form>'
                     '<p class="muted">Writes %s. Back up the file and passphrase offline; '
                     'the secret is never displayed here.</p>' % (
                         csrf_token,
                         ''.join('<option value="%s">%s</option>' % (scheme, scheme)
                                 for scheme in CREATE_SCHEMES),
                         _escape(wallet_dir / 'wallet.json')))
        else:
            body += ('<div class="banner">Wallet creation is disabled. Restart qsc-dashboard '
                     'with <code>--allow-wallet-create</code> to enable it.</div>')
        return _layout('wallet', refresh_seconds, body)

    @app.route('/wallet/create', methods=['POST'])
    def wallet_create():
        if not allow_wallet_create:
            return _layout('wallet', 0,
                           '<div class="banner">Wallet creation is disabled.</div>'), 403
        if not hmac.compare_digest(request.form.get('csrf', ''), csrf_token):
            return _layout('wallet', 0,
                           '<div class="banner">Invalid CSRF token.</div>'), 403
        scheme = request.form.get('scheme', 'ml_dsa_44')
        if scheme not in CREATE_SCHEMES:
            return _layout('wallet', 0,
                           '<div class="banner">Unsupported signature scheme.</div>'), 400
        passphrase = request.form.get('passphrase', '')
        wallet_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if wallet_path.exists():
            return _layout('wallet', 0,
                           '<div class="banner">A wallet already exists at %s.</div>'
                           % _escape(wallet_path)), 409
        try:
            wallet = Wallet(str(wallet_path))
            wallet.add_new_address(0, scheme)
            if passphrase:
                wallet.encrypt(passphrase)
            wallet.save()
            address = wallet.address_items[0].qaddress
        except Exception as exc:
            return _layout('wallet', 0,
                           '<div class="banner">Wallet creation failed: %s</div>'
                           % _escape(exc)), 500
        return redirect('/wallet?created=%s' % quote(address), code=303)

    return app


def parse_arguments():
    parser = argparse.ArgumentParser(description='QSC read-only node dashboard')
    parser.add_argument('--rpc-host', default='127.0.0.1')
    parser.add_argument('--rpc-port', type=int, default=19009)
    parser.add_argument('--bind', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--refresh', type=int, default=5)
    parser.add_argument('--wallet-dir', default='~/.qsc-dashboard-wallets')
    parser.add_argument('--allow-wallet-create', action='store_true', default=False)
    return parser.parse_args()


def main():
    args = parse_arguments()
    channel = grpc.insecure_channel('%s:%d' % (args.rpc_host, args.rpc_port))
    app = create_app(qsc_pb2_grpc.PublicAPIStub(channel), args.refresh,
                     wallet_dir=args.wallet_dir,
                     allow_wallet_create=args.allow_wallet_create)
    serve(app, host=args.bind, port=args.port)


if __name__ == '__main__':
    main()
