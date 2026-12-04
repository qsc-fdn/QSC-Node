# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Read-only explorer-style HTML dashboard for QSC node testing."""
import argparse
import base64
import html
import hmac
import json
import grpc
import os
import secrets
import socket
import tempfile
import threading
import time
import urllib.request
from urllib.parse import quote
from datetime import datetime, timezone
from pathlib import Path

import yaml

from flask import Flask, Response, jsonify, request
from waitress import serve

from qsc.core.Wallet import Wallet
from qsc.core import chainid
from qsc.core.txs.Transaction import Transaction
from qsc.core.txs.StakeTransaction import StakeTransaction
from qsc.core.txs.UnstakeTransaction import UnstakeTransaction
from qsc.core.txs.WithdrawStakeTransaction import WithdrawStakeTransaction
from qsc.crypto.address import address_from_pk as stateless_address_from_pk, \
    address_from_string, address_to_string
from qsc.crypto.slhdsa import SCHEMES as SLHDSA_SCHEMES
from qsc.core.state_commitment import account_primary_from_value
from qsc.core.validator_registry import POS_REGISTRY_ADDRESS, registry_from_value
from qsc.core import pos
from qsc.generated import qsc_pb2, qsc_pb2_grpc

STYLE = """:root{
  --bg:#0a0f1c;--bg-soft:#0d1524;--sidebar:#0b1220;--panel:#101a2c;--panel-2:#0d1626;
  --border:#1d2a40;--border-strong:#2a3d5c;--text:#e8eef9;--muted:#8fa1bd;
  --accent:#4c8dff;--accent-2:#7db0ff;--success:#2fbf71;--danger:#ff6b7a;--warning:#f7b955;
  --shadow:0 18px 50px rgba(0,0,0,.35);--radius:16px;--radius-sm:10px;
  --font:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,Inter,sans-serif;
  --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
  color-scheme:dark;
}
html[data-theme="light"]{
  --bg:#f3f6fb;--bg-soft:#eef3fa;--sidebar:#ffffff;--panel:#ffffff;--panel-2:#f7fafc;
  --border:#e1e8f2;--border-strong:#cbd7e8;--text:#0f1a2b;--muted:#5b6b84;
  --accent:#2563eb;--accent-2:#1d4ed8;--success:#14814a;--danger:#d92d45;--warning:#b7791f;
  --shadow:0 16px 40px rgba(15,35,60,.10);color-scheme:light;
}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%}
body{
  background:
    radial-gradient(1100px 560px at 10% -12%,rgba(76,141,255,.12),transparent 60%),
    radial-gradient(900px 480px at 102% -4%,rgba(124,58,237,.10),transparent 55%),
    var(--bg);
  color:var(--text);font-family:var(--font);font-size:14px;line-height:1.55;
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;
}
a{color:var(--accent);text-decoration:none}
a:hover{color:var(--accent-2)}
h1,h2,h3{margin:0;line-height:1.25;letter-spacing:-.2px}
.app{display:grid;grid-template-columns:248px minmax(0,1fr);min-height:100vh}
.sidebar{
  position:sticky;top:0;height:100vh;display:flex;flex-direction:column;gap:22px;
  padding:22px 16px;background:linear-gradient(180deg,var(--sidebar),var(--panel-2));
  border-right:1px solid var(--border);
}
.brand{display:flex;align-items:center;gap:11px;padding:4px 6px;color:var(--text)}
.brand:hover{color:var(--text)}
.logo{
  width:40px;height:40px;border-radius:12px;display:grid;place-items:center;
  font-weight:800;font-size:19px;color:#fff;
  background:linear-gradient(135deg,#2563eb,#7c3aed);
  box-shadow:0 8px 24px rgba(37,99,235,.35);
}
.brand-text{display:flex;flex-direction:column;line-height:1.1}
.brand-text strong{font-size:15px;letter-spacing:.4px}
.brand-text small{color:var(--muted);font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;margin-top:3px}
.nav{display:flex;flex-direction:column;gap:4px}
.nav-link{
  display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:10px;
  color:var(--muted);font-weight:600;font-size:13px;border:1px solid transparent;
}
.nav-link svg{flex:none;opacity:.85}
.nav-link:hover{color:var(--text);background:rgba(255,255,255,.04)}
.nav-link.active{
  color:var(--text);
  background:linear-gradient(90deg,rgba(76,141,255,.18),rgba(76,141,255,.04));
  border-color:rgba(76,141,255,.25);
}
.nav-link.active svg{opacity:1;color:var(--accent)}
.sidebar-foot{margin-top:auto;display:flex;flex-direction:column;gap:9px;padding:4px 6px}
.sidebar-foot small{color:var(--muted);font-size:10.5px}
.pill{
  display:inline-flex;align-items:center;gap:7px;padding:6px 10px;border:1px solid var(--border);
  border-radius:999px;background:rgba(255,255,255,.03);color:var(--muted);font-size:11px;font-weight:600;
}
.dot,.live-dot{width:7px;height:7px;border-radius:50%;background:var(--success);box-shadow:0 0 0 4px rgba(47,191,113,.12)}
.dot.bad{background:var(--danger);box-shadow:0 0 0 4px rgba(255,107,122,.12)}
.main{min-width:0;display:flex;flex-direction:column}
.topbar{
  position:sticky;top:0;z-index:5;display:flex;align-items:center;justify-content:space-between;
  gap:18px;padding:16px 28px;border-bottom:1px solid var(--border);
  background:rgba(10,15,28,.62);backdrop-filter:blur(10px);
}
html[data-theme="light"] .topbar{background:rgba(255,255,255,.78)}
.page-title .eyebrow,.eyebrow{
  color:var(--muted);font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.14em;
}
.page-title h1{font-size:20px;margin-top:3px}
.tools{display:flex;align-items:center;justify-content:flex-end;gap:10px;flex-wrap:wrap}
.search{
  display:flex;align-items:center;gap:8px;min-width:240px;padding:8px 11px;
  border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--panel);
}
.search svg{color:var(--muted);flex:none}
.search input{width:100%;border:0;outline:0;background:transparent;color:var(--text);font:inherit;font-size:13px}
.search input::placeholder{color:var(--muted)}
.refresh-badge{
  display:inline-flex;align-items:center;gap:7px;padding:7px 10px;border:1px solid var(--border);
  border-radius:999px;background:var(--panel);color:var(--muted);font-size:11px;font-weight:600;
}
.icon-btn{
  display:grid;place-items:center;width:36px;height:36px;border:1px solid var(--border);
  border-radius:var(--radius-sm);background:var(--panel);color:var(--muted);cursor:pointer;
}
.icon-btn:hover{color:var(--text);border-color:var(--border-strong)}
.icon-sun,.icon-moon{width:18px;height:18px}
.icon-moon{display:none}
html[data-theme="light"] .icon-sun{display:none}
html[data-theme="light"] .icon-moon{display:block}
.content{width:100%;max-width:1440px;margin:0 auto;padding:26px 28px 36px;flex:1}
.content>h2:first-child{display:none}
.content h2{font-size:16px;margin:24px 0 6px}
.footer{
  display:flex;justify-content:space-between;gap:18px;padding:15px 28px;border-top:1px solid var(--border);
  color:var(--muted);font-size:11px;
}
.eyebrow{margin-bottom:6px}
.hero{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(280px,1fr);gap:16px;margin:6px 0 20px}
.hero-card,.panel,.metric,.chart{
  background:linear-gradient(180deg,var(--panel),var(--panel-2));
  border:1px solid var(--border);border-radius:var(--radius);box-shadow:var(--shadow);
}
.hero-card{padding:22px 24px;display:flex;align-items:center;justify-content:space-between;gap:18px}
.hero h2{font-size:24px}
.sub{margin:7px 0 0;color:var(--muted);font-size:12.5px;word-break:break-word}
.state{
  font-size:11.5px;font-weight:700;padding:7px 12px;border-radius:999px;white-space:nowrap;
  color:var(--success);border:1px solid rgba(47,191,113,.35);background:rgba(47,191,113,.10);
}
.state.bad{color:var(--danger);border-color:rgba(255,107,122,.35);background:rgba(255,107,122,.10)}
.mini{padding:18px 20px}
.mini .row{display:flex;justify-content:space-between;gap:12px;padding:9px 0;border-bottom:1px solid var(--border);font-size:12.5px}
.mini .row:last-child{border-bottom:0}
.mini .row span:first-child{color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(188px,1fr));gap:13px;margin:16px 0}
.metric{padding:16px 17px;position:relative;overflow:hidden}
.metric:after{
  content:"";position:absolute;inset:auto -20% -60% auto;width:120px;height:120px;border-radius:50%;
  background:radial-gradient(circle,rgba(76,141,255,.12),transparent 65%);pointer-events:none;
}
.metric .label{color:var(--muted);font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.1em}
.metric .value{font-size:22px;font-weight:750;margin-top:6px;letter-spacing:-.4px;overflow-wrap:anywhere}
.metric .hint{color:var(--muted);font-size:11px;margin-top:3px}
.charts{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:16px}
.chart{padding:16px 18px}
.chart-head{display:flex;align-items:baseline;justify-content:space-between;gap:10px}
.chart h2{font-size:10.5px;text-transform:uppercase;letter-spacing:.1em;color:var(--muted);font-weight:700;margin:0}
.chart strong{font-size:13px}
.chart svg{
  width:100%;height:120px;display:block;margin-top:10px;border-radius:8px;
  background:linear-gradient(var(--border) 1px,transparent 1px);background-size:100% 28px;
}
table{
  width:100%;border-collapse:separate;border-spacing:0;margin-top:16px;font-size:12.5px;
  background:var(--panel);border:1px solid var(--border);border-radius:14px;overflow:hidden;
  box-shadow:var(--shadow);
}
th,td{padding:11px 14px;border-bottom:1px solid var(--border);text-align:left;vertical-align:top}
th{
  color:var(--muted);font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.09em;
  background:var(--panel-2);
}
tr:last-child td{border-bottom:0}
table tr:not(:first-child):hover td{background:rgba(76,141,255,.05)}
td:first-child{color:var(--text)}
td a{font-weight:600}
.hash{font-family:var(--mono);font-size:11px!important;font-weight:500!important;color:var(--muted);word-break:break-all;line-height:1.45}
.banner{
  border:1px solid rgba(255,107,122,.35);background:rgba(255,107,122,.08);color:var(--danger);
  padding:12px 14px;border-radius:12px;margin:14px 0;font-size:12.5px;
}
.muted{color:var(--muted)}
.empty{padding:22px;color:var(--muted);font-size:12.5px}
form.lookup{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:14px 0}
form.lookup input,form.lookup select,input[type="file"]{
  background:var(--panel);border:1px solid var(--border);color:var(--text);
  border-radius:var(--radius-sm);padding:10px 12px;font:inherit;font-size:13px;min-width:170px;
}
form.lookup input:focus,form.lookup select:focus{
  outline:0;border-color:var(--accent);box-shadow:0 0 0 3px rgba(76,141,255,.15);
}
form.lookup button,.btn{
  background:linear-gradient(180deg,var(--accent),#2f6fe0);color:#fff;border:0;
  border-radius:var(--radius-sm);padding:10px 16px;font:inherit;font-weight:700;cursor:pointer;
}
html[data-theme="light"] form.lookup button,html[data-theme="light"] .btn{background:linear-gradient(180deg,#2563eb,#1d4ed8)}
form.lookup button:hover,.btn:hover{filter:brightness(1.06)}
input[type="file"]{padding:8px 10px;cursor:pointer;max-width:100%}
@media(max-width:1100px){.hero{grid-template-columns:1fr}.charts{grid-template-columns:1fr}}
@media(max-width:900px){
  .app{grid-template-columns:1fr}
  .sidebar{
    position:static;height:auto;flex-direction:row;align-items:center;gap:14px;
    padding:12px 16px;border-right:0;border-bottom:1px solid var(--border);overflow-x:auto;
  }
  .brand{padding:0}
  .brand-text small{display:none}
  .nav{flex-direction:row;gap:4px}
  .nav-link{white-space:nowrap;padding:8px 10px;font-size:12px}
  .sidebar-foot{margin:0 0 0 auto;flex-direction:row;align-items:center;padding:0}
  .sidebar-foot small{display:none}
  .topbar{position:static;padding:14px 16px;flex-wrap:wrap}
  .content{padding:18px 16px 28px}
  .footer{padding:13px 16px}
}
@media(max-width:640px){
  .grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .metric .value{font-size:18px}
  .page-title h1{font-size:18px}
  .tools{width:100%}
  .search{flex:1;min-width:0}
  .hero-card{padding:18px}
  .hero h2{font-size:20px}
  form.lookup input,form.lookup select{min-width:0;flex:1 1 100%}
  form.lookup button{width:100%}
  th,td{padding:9px 10px}
}

.wallet-tabs{display:flex;flex-wrap:wrap;gap:2px;border-bottom:1px solid var(--border);margin:0 0 16px;overflow-x:auto}
.wallet-tab{
  appearance:none;border:0;background:transparent;color:var(--muted);padding:10px 14px;
  font:inherit;font-weight:700;font-size:13px;cursor:pointer;border-bottom:2px solid transparent;
  margin-bottom:-1px;white-space:nowrap;
}
.wallet-tab:hover{color:var(--text)}
.wallet-tab.active{color:var(--text);border-bottom-color:var(--accent)}
.wallet-panes{min-width:0}
.wallet-pane{display:none}
.wallet-pane.active{display:block}
.card{
  background:linear-gradient(180deg,var(--panel),var(--panel-2));border:1px solid var(--border);
  border-radius:var(--radius);box-shadow:var(--shadow);padding:20px 22px;
}
.section-head{margin-bottom:14px}
.section-head h2{font-size:16px;margin:0}
.section-head p{margin:4px 0 0;color:var(--muted);font-size:12px}
.wallet-pane form.lookup.form-grid{
  display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:0;
}
.field{display:flex;flex-direction:column;gap:6px;min-width:0}
.field.full{grid-column:1/-1}
.field label{
  color:var(--muted);font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.08em;
}
.field input,.field select{width:100%;min-width:0}
.wallet-pane form.lookup.form-grid button{grid-column:1/-1;width:100%}
.file-drop{
  display:flex;align-items:center;justify-content:center;gap:9px;min-height:56px;padding:14px;
  border:1.5px dashed var(--border-strong);border-radius:12px;background:var(--panel-2);
  color:var(--muted);cursor:pointer;font-size:12px;font-weight:600;text-align:center;
}
.file-drop:hover{border-color:var(--accent);color:var(--text)}
.file-drop input{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}
.card table{margin-top:14px;box-shadow:none}
.card .banner{margin-bottom:0}
#wallet-import-result h2{
  font-size:11px;text-transform:uppercase;letter-spacing:.09em;color:var(--muted);margin:16px 0 4px;
}

.or-divider{
  display:flex;align-items:center;gap:10px;margin:16px 0 12px;color:var(--muted);
  font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.12em;
}
.or-divider:before,.or-divider:after{content:"";height:1px;background:var(--border);flex:1}
textarea{
  width:100%;min-height:72px;resize:vertical;background:var(--panel);border:1px solid var(--border);
  color:var(--text);border-radius:var(--radius-sm);padding:10px 12px;font-family:var(--mono);
  font-size:11px;line-height:1.5;
}
textarea:focus{outline:0;border-color:var(--accent);box-shadow:0 0 0 3px rgba(76,141,255,.15)}
#wallet-private-key-import{width:100%;margin-top:8px}
#wallet-private-key-result{margin:8px 0 0;font-size:12px}
.link-btn{
  background:transparent;border:1px solid var(--border);color:var(--accent);
  border-radius:8px;padding:4px 10px;font:inherit;font-size:11px;font-weight:700;cursor:pointer;
}
.link-btn:hover{border-color:var(--accent);background:rgba(76,141,255,.08)}


@media(max-width:900px){.wallet-tab{padding:9px 11px}}
@media(max-width:640px){.wallet-pane form.lookup.form-grid{grid-template-columns:1fr}}
"""

CREATE_SCHEMES = tuple(s for s in ('ml_dsa_44', 'ml_dsa_65', 'ml_dsa_87', 'slh_dsa_sha2_256s')
                       if s in SLHDSA_SCHEMES)

WALLET_IMPORT_JS = r"""(function(){
  var input=document.getElementById('wallet-import');
  var out=document.getElementById('wallet-import-result');
  var ML=['ml_dsa_44','ml_dsa_65','ml_dsa_87'];
  var SIGNABLE=ML.concat(['slh_dsa_sha2_256s']);
  var SIGNABLE=['ml_dsa_44','ml_dsa_65','ml_dsa_87','slh_dsa_sha2_256s'];
  var SIG_SCHEME={2:'slh_dsa_sha2_256s',3:'ml_dsa_44',4:'ml_dsa_65',5:'ml_dsa_87'};
  var PK_SCHEME={64:'slh_dsa_sha2_256s',1312:'ml_dsa_44',1952:'ml_dsa_65',2592:'ml_dsa_87'};
  function hexToBytes(h){
    var s=String(h||'').replace(/^0x/i,''); var out=new Uint8Array(s.length/2);
    for(var i=0;i<out.length;i++){out[i]=parseInt(s.substr(i*2,2),16);} return out;
  }
  function bytesToHex(b){
    var s=''; for(var i=0;i<b.length;i++){s+=('0'+b[i].toString(16)).slice(-2);} return s;
  }
  function schemeOf(it){
    var pk=String(it.pk||'').replace(/^0x/i,'');
    if(pk.length%2===0 && PK_SCHEME[pk.length/2]){return PK_SCHEME[pk.length/2];}
    if(it.signatureType!=null && SIG_SCHEME[it.signatureType]){return SIG_SCHEME[it.signatureType];}
    return it.hashFunction||it.hash_function||'';
  }
  var HEXLEN={'ml_dsa_44':5120,'ml_dsa_65':8064,'ml_dsa_87':9792,'slh_dsa_sha2_256s':256};
  function esc(v){
    return String(v==null?'':v).replace(/[&<>"']/g,function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  function render(items, encrypted){
    out.innerHTML='';
    window.qscImported=items;
    window.qscWalletEncrypted=!!encrypted;
    var rows='', addresses=[];
    for(var i=0;i<items.length;i++){
      var it=items[i]; var a=it.address||it.qaddress||'';
      if(!a){continue;}
      var scheme=schemeOf(it);
      var type=(it.signatureType==null?'':it.signatureType);
      if(it._locked===undefined){it._locked=!!encrypted;}
      var ml=SIGNABLE.indexOf(scheme)>=0;
      var canTransfer=!it._locked && SIGNABLE.indexOf(scheme)>=0 && it.pk && it.hexseed;
      var action='';
      if(canTransfer){
        action='<button type="button" class="link-btn" data-transfer-index="'+i+'">Transfer</button>';
      }else if(ml && it.pk && it.hexseed && it._locked){
        action='<button type="button" class="link-btn" data-unlock-index="'+i+'">Unlock</button>';
      }else if(!ml && it.pk){
        action='<span class="muted">unsupported scheme</span>';
      }else{
        action='<span class="muted">view only</span>';
      }
      rows+='<tr><td class="hash">'+esc(a)+'</td><td>'+esc(scheme)+'</td>'+
            '<td id="wallet-balance-'+addresses.length+'">Loading...</td>'+
            '<td>'+esc(type)+'</td><td>'+action+'</td></tr>';
      addresses.push(a);
    }
    var exportBox=items.length?('<p class="export-row"><button type="button" class="btn" '+
      'id="wallet-export">Export wallet</button> <span id="wallet-export-result" class="muted">'+
      'Saves wallet.json on this computer; nothing is sent to the server.</span></p>'):'';
    out.innerHTML='<h2>Imported addresses</h2><table><tr><th>Address</th><th>Scheme</th>'+
                  '<th>Balance</th><th>Type</th><th>Action</th></tr>'+rows+'</table>'+exportBox;
    window.qscExportWallet=exportWallet;
    if(addresses.length){
      fetch('/api/wallet/addresses',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({addresses:addresses})}).then(function(r){return r.json();}).then(function(res){
          (res.results||[]).forEach(function(item,i){
            var el=document.getElementById('wallet-balance-'+i);
            if(el){el.textContent=item.error?'error':(item.balance||'-');}
          });
        }).catch(function(){
          for(var i=0;i<addresses.length;i++){
            var el=document.getElementById('wallet-balance-'+i); if(el){el.textContent='-';}
          }
        });
    }
    var sel=document.getElementById('transfer-address');
    if(sel){
      sel.innerHTML='';
      var added=0;
      for(var j=0;j<items.length;j++){
        var cit=items[j]; var ca=cit.address||cit.qaddress||'';
        var cs=schemeOf(cit);
        if(!ca || !cit.pk || !cit.hexseed){continue;}
        var label=ca+' - '+cs;
        if(cit._locked){label+=' (locked)';}
        if(SIGNABLE.indexOf(cs)<0){label+=' (unsupported)';}
        var opt=document.createElement('option'); opt.value=String(j);
        opt.textContent=label; sel.appendChild(opt); added++;
      }
      if(!added){
        var on=document.createElement('option'); on.value='';
        on.textContent='(no imported address with key material)';
        sel.appendChild(on);
      }
    }
  }
  function exportWallet(){
    var items=window.qscImported||[];
    var msg=document.getElementById('wallet-export-result');
    if(!items.length){return;}
    var locked=0;
    for(var i=0;i<items.length;i++){ if(items[i]._locked){locked++;} }
    if(locked && locked!==items.length){
      if(msg){msg.textContent='Unlock every address before exporting.';}
      return;
    }
    var addresses=[];
    for(var j=0;j<items.length;j++){
      var src=items[j], copy={};
      for(var k in src){ if(k!=='_locked'){copy[k]=src[k];} }
      if(!copy.address && copy.qaddress){copy.address=copy.qaddress;}
      delete copy.qaddress;
      addresses.push(copy);
    }
    var payload={addresses:addresses, encrypted:locked===items.length && items.length>0, version:1};
    var blob=new Blob([JSON.stringify(payload,null,2)],{type:'application/json'});
    var stamp=new Date().toISOString().replace(/[-:]/g,'').replace(/\..*/,'').replace('T','-');
    var a=document.createElement('a');
    a.href=URL.createObjectURL(blob);
    a.download='qsc-wallet-'+stamp+'.json';
    document.body.appendChild(a);
    a.click();
    setTimeout(function(){URL.revokeObjectURL(a.href); a.remove();},1000);
    if(msg){msg.textContent='Exported '+addresses.length+' address'+
      (addresses.length===1?'':'es')+
      (payload.encrypted?' (encrypted; the passphrase is needed to re-import).':'.');}
  }
  window.qscRenderImported=render;
  function switchToTransfer(idx){
    var sel=document.getElementById('transfer-address');
    if(sel){sel.value=String(idx);}
    if(typeof window.qscShowWalletTab==='function'){
      window.qscShowWalletTab('transfer');
    }else{
      var tab=document.querySelector('[data-wallet-tab="transfer"]');
      if(tab){tab.click();}
    }
  }
  out.addEventListener('click',function(ev){
    var t=ev.target;
    var exportBtn=t && t.closest ? t.closest('#wallet-export') : null;
    if(exportBtn){
      ev.preventDefault();
      exportWallet();
      return;
    }
    var transferBtn=t && t.closest ? t.closest('[data-transfer-index]') : null;
    if(transferBtn){
      ev.preventDefault();
      switchToTransfer(transferBtn.getAttribute('data-transfer-index'));
      return;
    }
    var unlockBtn=t && t.closest ? t.closest('[data-unlock-index]') : null;
    if(!unlockBtn){return;}
    ev.preventDefault();
    var idx=parseInt(unlockBtn.getAttribute('data-unlock-index'),10);
    var items=window.qscImported||[];
    var it=items[idx];
    if(!it){return;}
    var passEl=document.getElementById('wallet-import-passphrase');
    var pass=passEl?passEl.value:'';
    if(!pass){
      if(passEl){passEl.focus();}
      window.alert('Enter the wallet passphrase above, then click Unlock.');
      return;
    }
    try{
      if(!window.QSCWalletCrypto || typeof window.QSCWalletCrypto.decrypt!=='function'){
        throw new Error('unlock helper not loaded');
      }
      var scheme=schemeOf(it);
      var hex=window.QSCWalletCrypto.decrypt(it.hexseed, pass);
      if(hex.indexOf('0x')===0 || hex.indexOf('0X')===0){hex=hex.slice(2);}
      var expected=HEXLEN[scheme];
      if(expected && (!/^[0-9a-fA-F]+$/.test(hex) || hex.length!==expected)){
        throw new Error('wrong passphrase or corrupted wallet');
      }
      it.hexseed=hex;
      it._locked=false;
      render(items,false);
    }catch(e){
      window.alert('Could not unlock: '+(e && e.message ? e.message : e));
    }
  });
  input.addEventListener('change',async function(){
    out.innerHTML='';
    var f=input.files[0]; if(!f){return;}
    try{
      var data=JSON.parse(await f.text());
      var items=[];
      if(Array.isArray(data)){items=data;}
      else if(Array.isArray(data.addresses)){items=data.addresses;}
      else if(data && (data.address||data.qaddress)){items=[data];}
      if(!items.length){out.textContent='No addresses found in this wallet file.';return;}
      render(items, !!data.encrypted);
    }catch(e){out.textContent='Could not parse this wallet file: '+e;}
    finally{input.value='';}
  });
})();"""
WALLET_TRANSFER_JS = r"""
(function(){
  var form=document.getElementById('transfer-form');
  if(!form){return;}
  var out=document.getElementById('transfer-result');
  var SIGNABLE=['ml_dsa_44','ml_dsa_65','ml_dsa_87','slh_dsa_sha2_256s'];
  var SIG_SCHEME={2:'slh_dsa_sha2_256s',3:'ml_dsa_44',4:'ml_dsa_65',5:'ml_dsa_87'};
  var PK_SCHEME={64:'slh_dsa_sha2_256s',1312:'ml_dsa_44',1952:'ml_dsa_65',2592:'ml_dsa_87'};
  function schemeOf(it){
    var pk=String(it.pk||'').replace(/^0x/i,'');
    if(pk.length%2===0 && PK_SCHEME[pk.length/2]){return PK_SCHEME[pk.length/2];}
    if(it.signatureType!=null && SIG_SCHEME[it.signatureType]){return SIG_SCHEME[it.signatureType];}
    return it.hashFunction||it.hash_function||'';
  }
  function hexToBytes(h){
    var s=String(h||'').replace(/^0x/i,''); var out=new Uint8Array(s.length/2);
    for(var i=0;i<out.length;i++){out[i]=parseInt(s.substr(i*2,2),16);} return out;
  }
  function bytesToHex(b){
    var s=''; for(var i=0;i<b.length;i++){s+=('0'+b[i].toString(16)).slice(-2);} return s;
  }
  form.addEventListener('submit', async function(ev){
    ev.preventDefault();
    out.textContent='';
    try{
      var items=window.qscImported||[];
      var sel=document.getElementById('transfer-address');
      var it=items[parseInt(sel.value,10)];
      if(!it){ throw new Error('Import a wallet first.'); }
      var scheme=schemeOf(it);
      if(SIGNABLE.indexOf(scheme)<0){
        throw new Error('Unsupported signature scheme: '+scheme);
      }
      if(it._locked){
        var passEl=document.getElementById('transfer-passphrase');
        var pass=passEl?passEl.value:'';
        if(!pass){ throw new Error('Enter the wallet passphrase to sign with this encrypted address.'); }
        if(!window.QSCWalletCrypto || typeof window.QSCWalletCrypto.decrypt!=='function'){
          throw new Error('Unlock helper not loaded; refresh the page.');
        }
        var hex=window.QSCWalletCrypto.decrypt(it.hexseed, pass);
        if(hex.indexOf('0x')===0 || hex.indexOf('0X')===0){hex=hex.slice(2);}
        var need={'ml_dsa_44':5120,'ml_dsa_65':8064,'ml_dsa_87':9792}[scheme];
        if(need && (!/^[0-9a-fA-F]+$/.test(hex) || hex.length!==need)){
          throw new Error('Wrong wallet passphrase or corrupted key.');
        }
        it.hexseed=hex; it._locked=false;
        var setTo=sel.value;
        if(typeof window.qscRenderImported==='function'){
          window.qscRenderImported(items,false);
          var sel2=document.getElementById('transfer-address');
          if(sel2){sel2.value=setTo;}
        }
      }
      var sk=it.hexseed||'', pk=it.pk||'', from=it.address||it.qaddress||'';
      if(!sk||!pk||!from){ throw new Error('Wallet entry is missing key material.'); }
      var to=(document.getElementById('transfer-to').value||'').trim();
      var amountQ=parseFloat(document.getElementById('transfer-amount').value);
      var feeQ=parseFloat(document.getElementById('transfer-fee').value||'0');
      if(!(amountQ>0)){ throw new Error('Enter an amount greater than 0.'); }
      if(!(feeQ>=0)){ throw new Error('Fee must be >= 0.'); }
      var amount=Math.round(amountQ*1e9), fee=Math.round(feeQ*1e9);
      var prep=await fetch('/api/transfer/prepare',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({pk:pk,from:from,to:to,amount:amount,fee:fee})});
      var p=await prep.json();
      if(!prep.ok || p.error){ throw new Error(p.error||('prepare failed ('+prep.status+')')); }
      var sig;
      if(scheme==='slh_dsa_sha2_256s'){
        if(!window.sphincs || typeof window.sphincs.signDetached!=='function'){
          throw new Error('SLH-DSA signer not loaded; refresh the page.');
        }
        var full=await window.sphincs.signDetached(hexToBytes(p.hash), hexToBytes(sk));
        if(full.length===29794){full=full.subarray(2);}
        sig=bytesToHex(full);
      }else{
        if(!window.QSCPQ){ throw new Error('Signer not loaded; refresh the page.'); }
        sig=QSCPQ.sign(scheme, p.hash, sk);
      }
      var sub=await fetch('/api/transfer/submit',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({tx:p.tx,signature:sig})});
      var r=await sub.json();
      if(!sub.ok || r.error){ throw new Error(r.error||('submit failed ('+sub.status+')')); }
      out.textContent='Submitted: '+r.code+(r.description?(' - '+r.description):'')+(r.txhash?(' | '+r.txhash):'');
    }catch(e){ out.textContent='Transfer failed: '+(e && e.message ? e.message : e); }
  });
})();
"""

WALLET_TABS_JS = r"""(function(){
  var tabs=document.querySelectorAll('[data-wallet-tab]');
  var panes=document.querySelectorAll('[data-wallet-pane]');
  function show(name){
    tabs.forEach(function(t){t.classList.toggle('active',t.getAttribute('data-wallet-tab')===name);});
    panes.forEach(function(p){p.classList.toggle('active',p.getAttribute('data-wallet-pane')===name);});
    try{history.replaceState(null,'',location.pathname+location.search+'#'+name);}catch(e){}
  }
  window.qscShowWalletTab=show;
  tabs.forEach(function(t){t.addEventListener('click',function(){show(t.getAttribute('data-wallet-tab'));});});
  var initial=location.hash.replace('#','');
  if(!document.querySelector('[data-wallet-pane="'+initial+'"]')){initial='lookup';}
  if(location.search.indexOf('address=')>=0){initial='lookup';}
  show(initial);
})();
"""

STAKING_JS = r"""(function(){
  var form=document.getElementById('staking-form');
  if(!form){return;}
  var out=document.getElementById('staking-result');
  var keyEl=document.getElementById('staking-key');
  var hintEl=document.getElementById('staking-hint');
  var key={pk:'',sk:'',scheme:''};
  function updateHint(){
    if(!hintEl){return;}
    var finality=window.QSC_FINALITY;
    var sel=document.getElementById('staking-node');
    var action=document.getElementById('staking-action').value;
    var amt=parseFloat(document.getElementById('staking-amount').value||'0');
    hintEl.textContent='';
    if(!finality||action!=='unstake'||!(amt>0)||!sel||!sel.options.length){return;}
    var opt=sel.options[sel.selectedIndex];
    var staked=parseFloat(opt.getAttribute('data-staked')||'0');
    var minStake=parseFloat(finality.min_stake||'0');
    if(!(staked>0)){return;}
    if(staked-amt>=minStake){return;}
    var name=opt.getAttribute('data-name')||'';
    var after=Math.max(0,(finality.active||0)-1);
    var quorum=Math.max(1,Math.floor((2*after+2)/3));
    var localList=finality.local||[];
    var localAfter=Math.max(0,localList.indexOf(name)>=0?localList.length-1:localList.length);
    var remote=Math.max(0,after-localAfter);
    hintEl.textContent='After this unstake the validator falls below the minimum stake: '+after+
      ' active validator'+(after===1?'':'s')+
      ', '+quorum+' vote'+(quorum===1?'':'s')+' needed, '+localAfter+' on this machine, '+
      remote+' remote. '+(remote>=quorum?
        'Quorum would still be reachable without this machine.':
        'Quorum would depend on this machine staying online.');
  }
  ['staking-node','staking-action','staking-amount'].forEach(function(id){
    var el=document.getElementById(id);
    if(!el){return;}
    el.addEventListener('change',updateHint);
    el.addEventListener('input',updateHint);
  });
  function msg(e){return e && e.message ? e.message : String(e);}
  function schemeOf(alg){
    var a=String(alg||'').toLowerCase();
    if(a.indexOf('slh')===0){return 'slh_dsa_sha2_256s';}
    if(a==='ml_dsa_44'||a==='ml_dsa_65'||a==='ml_dsa_87'){return a;}
    return a;
  }
  function hexToBytes(h){
    var s=String(h||'').replace(/^0x/i,''); var o=new Uint8Array(s.length/2);
    for(var i=0;i<o.length;i++){o[i]=parseInt(s.substr(i*2,2),16);} return o;
  }
  function bytesToHex(b){
    var s=''; for(var i=0;i<b.length;i++){s+=('0'+b[i].toString(16)).slice(-2);} return s;
  }
  keyEl.addEventListener('change',async function(){
    var f=keyEl.files[0]; if(!f){return;}
    out.textContent='';
    try{
      var data=JSON.parse(await f.text());
      var pk=String(data.public_key||data.pk||'').replace(/^0x/i,'');
      var sk=String(data.secret_key||data.hexseed||'').replace(/^0x/i,'');
      if(!pk||!sk){throw new Error('not a validator key file (expected public_key and secret_key)');}
      var scheme=schemeOf(data.algorithm||data.hashFunction||'');
      var res=await fetch('/api/wallet/address-from-pk',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({pk:pk})});
      var d=await res.json();
      if(!res.ok||d.error){throw new Error(d.error||('address derivation failed ('+res.status+')'));}
      key={pk:pk,sk:sk,scheme:scheme};
      var sel=document.getElementById('staking-node');
      if(sel){
        for(var i=0;i<sel.options.length;i++){
          if(String(sel.options[i].value).toLowerCase()===String(d.address).toLowerCase()){sel.selectedIndex=i;}
        }
      }
      out.textContent='Loaded key '+(data.key_id?(data.key_id+' '):'')+'for '+d.address+' ('+scheme+').';
    }catch(e){ key={pk:'',sk:'',scheme:''}; out.textContent='Key load failed: '+msg(e); }
  });
  form.addEventListener('submit',async function(ev){
    ev.preventDefault(); out.textContent='';
    try{
      if(!key.pk||!key.sk){throw new Error('Choose the validator key file (pos-*.json) first.');}
      var sel=document.getElementById('staking-node');
      var from=sel?String(sel.value||''):'';
      var action=document.getElementById('staking-action').value;
      var amountQ=parseFloat(document.getElementById('staking-amount').value);
      var feeQ=parseFloat(document.getElementById('staking-fee').value||'0');
      if(!(amountQ>0)){throw new Error('Enter an amount greater than 0.');}
      if(!(feeQ>=0)){throw new Error('Fee must be >= 0.');}
      var amount=Math.round(amountQ*1e9), fee=Math.round(feeQ*1e9);
      var prep=await fetch('/api/staking/prepare',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({action:action,pk:key.pk,from:from,amount:amount,fee:fee})});
      var p=await prep.json();
      if(!prep.ok||p.error){throw new Error(p.error||('prepare failed ('+prep.status+')'));}
      var sig;
      if(key.scheme==='slh_dsa_sha2_256s'){
        if(!window.sphincs||typeof window.sphincs.signDetached!=='function'){
          throw new Error('SLH-DSA signer not loaded; refresh the page.');
        }
        var full=await window.sphincs.signDetached(hexToBytes(p.hash),hexToBytes(key.sk));
        if(full.length===29794){full=full.subarray(2);}
        sig=bytesToHex(full);
      }else{
        if(!window.QSCPQ){throw new Error('Signer not loaded; refresh the page.');}
        sig=QSCPQ.sign(key.scheme,p.hash,key.sk);
      }
      var sub=await fetch('/api/staking/submit',{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({tx:p.tx,signature:sig})});
      var r=await sub.json();
      if(!sub.ok||r.error){throw new Error(r.error||('submit failed ('+sub.status+')'));}
      out.textContent='Submitted: '+r.code+(r.description?(' - '+r.description):'')+
        (r.txhash?(' | '+r.txhash):'')+'. It confirms in the next block.';
    }catch(e){ out.textContent='Staking failed: '+msg(e); }
  });
})();"""

WALLET_PRIVATE_KEY_JS = r"""(function(){
  var input=document.getElementById('wallet-private-key');
  var btn=document.getElementById('wallet-private-key-import');
  var msg=document.getElementById('wallet-private-key-result');
  if(!input||!btn){return;}
  var TYPES={ml_dsa_44:3,ml_dsa_65:4,ml_dsa_87:5,slh_dsa_sha2_256s:2};
  btn.addEventListener('click',async function(){
    msg.textContent='';
    var raw=(input.value||'').trim().replace(/^0x/i,'').replace(/\s+/g,'');
    if(!/^[0-9a-fA-F]+$/.test(raw)||raw.length%2){
      msg.textContent='Invalid hex private key.';return;
    }
    var bytes=raw.length/2, scheme=null;
    if(bytes===2560){scheme='ml_dsa_44';}
    else if(bytes===4032){scheme='ml_dsa_65';}
    else if(bytes===4896){scheme='ml_dsa_87';}
    else if(bytes===128){scheme='slh_dsa_sha2_256s';}
    if(!scheme){msg.textContent='Unrecognized private-key length ('+bytes+' bytes).';return;}
    try{
      var pk;
      if(scheme==='slh_dsa_sha2_256s'){
        pk=raw.slice(128);
      }else{
        if(!window.QSCPQ||typeof QSCPQ.publicKey!=='function'){
          throw new Error('Signer not loaded; refresh the page.');
        }
        pk=QSCPQ.publicKey(scheme, raw);
      }
      var res=await fetch('/api/wallet/address-from-pk',{method:'POST',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({pk:pk})});
      var data=await res.json();
      if(!res.ok||data.error){throw new Error(data.error||('address derivation failed ('+res.status+')'));}
      var item={address:data.address,pk:pk,hexseed:raw,hashFunction:scheme,
                signatureType:TYPES[scheme],height:0,index:0};
      if(typeof window.qscRenderImported!=='function'){
        throw new Error('Importer not ready; refresh the page.');
      }
      window.qscRenderImported([item], false);
      input.value='';
      msg.textContent='Private key imported. Balance is below; use the Transfer tab for ML-DSA keys.';
    }catch(e){msg.textContent='Import failed: '+(e&&e.message?e.message:e);}
  });
})();
"""


TABS = (('status', '/', 'Status'), ('blocks', '/blocks', 'Blocks'),
        ('transactions', '/transactions', 'Transactions'),
        ('unconfirmed', '/unconfirmed', 'Unconfirmed'),
        ('richlist', '/richlist', 'Rich list'), ('peers', '/peers', 'Peers'),
        ('staking', '/staking', 'Staking'), ('wallet', '/wallet', 'Wallet'))


def _escape(value):
    return html.escape(str(value))


TAB_ICONS = {
    'status': ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
               'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
               'stroke-linejoin="round"><path d="M3 12h4l2 6 4-14 2 8h6"/></svg>'),
    'blocks': ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
               'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
               'stroke-linejoin="round"><path d="M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3z"/>'
               '<path d="M4 7.5l8 4.5 8-4.5M12 12v9"/></svg>'),
    'transactions': ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
                     'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
                     'stroke-linejoin="round"><path d="M4 7h13m0 0l-3-3m3 3l-3 3"/>'
                     '<path d="M20 17H7m0 0l3-3m-3 3l3 3"/></svg>'),
    'unconfirmed': ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
                    'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
                    'stroke-linejoin="round"><circle cx="12" cy="12" r="8.5"/>'
                    '<path d="M12 7.5v5l3 2"/></svg>'),
    'richlist': ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
                 'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
                 'stroke-linejoin="round"><path d="M4 6h16M4 12h16M4 18h10"/>'
                 '<circle cx="19" cy="18" r="2.2"/></svg>'),
    'peers': ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
              'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
              'stroke-linejoin="round"><circle cx="9" cy="8.5" r="3"/>'
              '<path d="M3.5 19.5c0-3 2.5-5 5.5-5s5.5 2 5.5 5"/>'
              '<circle cx="17" cy="8" r="2.2"/>'
              '<path d="M17 12.5c2 0 3.5 1.3 3.5 3.2"/></svg>'),
    'staking': ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
                'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
                'stroke-linejoin="round"><path d="M12 3l7 4v6c0 4-3 6.5-7 8-4-1.5-7-4-7-8V7l7-4z"/>'
                '<path d="M9 11.5l2.2 2.2L15.5 9"/></svg>'),
    'wallet': ('<svg viewBox="0 0 24 24" width="18" height="18" fill="none" '
               'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
               'stroke-linejoin="round"><rect x="3" y="6" width="18" height="13" rx="2.5"/>'
               '<path d="M3 10.5h18"/><circle cx="17" cy="14.5" r="1.2"/></svg>'),
}


def _layout(active, refresh, body):
    refresh_meta = ('<meta http-equiv="refresh" content="%d">' % refresh
                    if refresh > 0 else '')
    nav = ''.join(
        '<a class="nav-link%s" href="%s">%s<span>%s</span></a>' % (
            ' active' if key == active else '', href,
            TAB_ICONS.get(key, ''), _escape(label))
        for key, href, label in TABS)
    title = next((label for key, _, label in TABS if key == active), 'Explorer')
    refresh_badge = ('<span class="refresh-badge"><span class="live-dot"></span>%ds</span>'
                     % refresh) if refresh > 0 else ''
    refresh_text = ('Auto-refresh %ds' % refresh) if refresh > 0 else 'Manual refresh'
    parts = [
        '<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8">',
        refresh_meta,
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<title>', _escape(title), ' · QSC Explorer</title>',
        '<style>', STYLE, '</style>',
        '<script>(function(){try{var t=localStorage.getItem("qsc-theme");'
        'if(t){document.documentElement.dataset.theme=t;}}catch(e){}})();</script>',
        '</head><body><div class="app">',
        '<aside class="sidebar"><a class="brand" href="/"><span class="logo">Q</span>',
        '<span class="brand-text"><strong>QSC</strong><small>Explorer</small></span></a>',
        '<nav class="nav">', nav, '</nav>',
        '<div class="sidebar-foot"><span class="pill"><span class="dot"></span>PoS network</span>',
        '<small>Read-only · Quantum Safe Coin</small></div></aside>',
        '<div class="main"><header class="topbar"><div class="page-title">',
        '<span class="eyebrow">Network</span><h1>', _escape(title), '</h1></div>',
        '<div class="tools"><form class="search" action="/wallet" method="get">',
        '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" '
        'stroke-width="1.8" stroke-linecap="round"><circle cx="11" cy="11" r="7"/>'
        '<path d="M20 20l-3.5-3.5"/></svg>',
        '<input name="address" placeholder="Search Q address" autocomplete="off" '
        'aria-label="Search address"></form>',
        refresh_badge,
        '<button class="icon-btn" id="theme-toggle" type="button" aria-label="Toggle theme">',
        '<svg class="icon-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="4"/>'
        '<path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4'
        'M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/></svg>',
        '<svg class="icon-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M21 13.2A8.5 8.5 0 1 1 10.8 3 7 7 0 0 0 21 13.2z"/></svg>',
        '</button></div></header><main class="content">', body, '</main>',
        '<footer class="footer"><span>QSC Explorer · read-only dashboard</span>',
        '<span>', refresh_text, '</span></footer></div></div>',
        '<script>(function(){var root=document.documentElement;'
        'var btn=document.getElementById("theme-toggle");if(!btn){return;}'
        'btn.addEventListener("click",function(){var next='
        'root.getAttribute("data-theme")==="light"?"dark":"light";'
        'root.setAttribute("data-theme",next);'
        'try{localStorage.setItem("qsc-theme",next);}catch(e){}});})();</script>',
        '</body></html>',
    ]
    return ''.join(parts)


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


def _qsc(value):
    try:
        return '%.4f QSC' % (int(value) / 1e9)
    except (TypeError, ValueError):
        return str(value)


def _hex(value):
    return bytes(value).hex()



def fetch_tps(stub, quantity=30):
    try:
        response = stub.GetLatestData(qsc_pb2.GetLatestDataReq(
            filter=qsc_pb2.GetLatestDataReq.BLOCKHEADERS, quantity=quantity), timeout=RPC_TIMEOUT)
        blocks = list(response.blockheaders)
    except Exception:
        return '-', '', '-'
    if len(blocks) < 2:
        return '0.00', '', '0.00'
    txs = 0
    rates = []
    last_tps = 0.0
    previous = blocks[0].header.timestamp_seconds
    for index, block in enumerate(blocks):
        timestamp = block.header.timestamp_seconds
        count = sum(block.transaction_count.count.values())
        # One transaction is the coinbase; report user-transaction throughput.
        count = max(0, count - 1)
        txs += count
        if index:
            delta = timestamp - previous
            rate = count / delta if delta > 0 else 0.0
            rates.append(rate)
            if count:
                last_tps = rate
        previous = timestamp
    elapsed = blocks[-1].header.timestamp_seconds - blocks[0].header.timestamp_seconds
    tps = txs / elapsed if elapsed > 0 else 0.0
    return '%.2f' % tps, _sparkline(rates[-120:]), '%.2f' % last_tps

def fetch_stats(stub, consensus_mode='unknown'):
    info = rpc_call(stub.GetNodeState, qsc_pb2.GetNodeStateReq()).info
    stats = rpc_call(stub.GetStats, qsc_pb2.GetStatsReq(include_timeseries=True))
    chain = rpc_call(stub.GetChainStats, qsc_pb2.GetChainStatsReq())
    cert = rpc_call(stub.GetFinalityCertificate, qsc_pb2.GetFinalityCertificateReq())
    tps, tps_points, tps_last = fetch_tps(stub)
    is_pos = str(consensus_mode).startswith('PoS')
    state = qsc_pb2.NodeInfo.State.Name(info.state)
    series = list(stats.block_timeseries)[-120:]
    last = series[-1] if series else None
    finalized = max(info.finalized_height, cert.finalized_height)
    return {
        'updated': datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC'),
        'version': info.version, 'network_id': info.network_id, 'state': state,
        'consensus': consensus_mode,
        'synced': info.state == qsc_pb2.NodeInfo.SYNCED,
        'height': info.block_height, 'finalized_height': finalized,
        'finality_lag': max(0, info.block_height - finalized),
        'connections': info.num_connections, 'known_peers': info.num_known_peers,
        'uptime': '%ds' % info.uptime, 'block_reward': _qsc(stats.block_last_reward),
        'base_fee': info.base_fee, 'tx_pool': 'n/a', 'state_size': '%d MB' % int(round(float(chain.state_size_mb))),
        'difficulty': 'n/a (PoS)' if is_pos else (last.difficulty if last is not None else '-'),
        'hash_rate': 'n/a (PoS)' if is_pos else (_hash_rate(last.hash_power) if last is not None else '-'),
        'last_block_hash': _hex(info.block_last_hash) if info.block_last_hash else '-',
        'height_points': _sparkline([p.number for p in series]),
        'difficulty_points': '' if is_pos else _sparkline([p.difficulty for p in series]),
        'hash_points': '' if is_pos else _sparkline([p.hash_power for p in series]),
        'time_points': _sparkline([p.time_movavg or p.time_last for p in series]),
        'block_time_mean': stats.block_time_mean, 'block_time_sd': stats.block_time_sd,
        'total_supply': '%.4f QSC' % float(stats.coins_total_supply),
        'emitted': _qsc(stats.coins_emitted), 'epoch': stats.epoch,
        'network_uptime': stats.uptime_network, 'tps': tps, 'tps_points': tps_points, 'tps_last': tps_last,
        'error': '',
    }


def _status_body(data):
    if data['error']:
        banner = '<div class="banner">%s</div>' % _escape(data['error'])
    else:
        banner = ''
    is_pos = str(data.get('consensus', '')).startswith('PoS')
    charts = ''
    if data['height_points']:
        chart_specs = [
            ('Height', data['height'], data['height_points'], '#4ea1ff'),
            ('Block time', '%ss avg' % data['block_time_mean'], data['time_points'], '#f7b955'),
            ('TPS', data['tps'], data['tps_points'], '#ff8f70'),
        ]
        if not is_pos:
            chart_specs.insert(1, ('Difficulty', data['difficulty'], data['difficulty_points'], '#b18cff'))
            chart_specs.insert(2, ('Hash rate', data['hash_rate'], data['hash_points'], '#35d07f'))
        for title, value, points, color in chart_specs:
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
        ('Emitted', data['emitted'], 'rewards + genesis'),
        ('Epoch', data['epoch'], 'network uptime %ss' % data['network_uptime']),
        ('TPS', data['tps'], 'user tx/s, last 30 blocks'),
        ('TPS (last block)', data['tps_last'], 'user tx/s'),
        ('Consensus', data['consensus'], 'active block-production mode'),
    )
    cards = tuple(card for card in cards
                  if not is_pos or card[0] not in ('Difficulty', 'Network hash rate'))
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
        filter=qsc_pb2.GetLatestDataReq.BLOCKHEADERS, quantity=quantity), timeout=RPC_TIMEOUT)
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
        quantity=quantity), timeout=RPC_TIMEOUT)
    items = response.transactions if confirmed else response.transactions_unconfirmed
    rows = []
    for item in items:
        tx = item.tx
        height = item.header.block_number if item.header is not None else 'pending'
        tx_type = tx.WhichOneof('transactionType') or '-'
        rows.append((_escape(height), _escape(tx_type),
                     _escape(_hex(tx.transaction_hash)), _escape(_hex(item.addr_from)),
                     _escape(_qsc(tx.fee)), _escape(item.size)))
    return rows


def _peer_label(address, aliases, default_alias):
    if address in aliases:
        return aliases[address]
    if address.startswith('127.0.0.1') and default_alias:
        return default_alias
    return address


def collect_push_nodes(nodes):
    """Read every node's public API so a tunnel-less peer can display it."""
    from qsc.core.misc.grpc_config import channel as grpc_channel
    out = {}
    for node in nodes or []:
        name = node.get('name')
        api = node.get('api')
        if not name or not api:
            continue
        try:
            node_channel = grpc_channel(api)
            try:
                info = rpc_call(qsc_pb2_grpc.PublicAPIStub(node_channel).GetNodeState,
                                qsc_pb2.GetNodeStateReq()).info
            finally:
                node_channel.close()
            out[name] = {'height': info.block_height, 'hash': _hex(info.block_last_hash),
                         'version': info.version, 'state': 'local feed'}
        except Exception:
            out[name] = {'height': '-', 'hash': '-', 'version': '-', 'state': 'unreachable'}
    return out


def start_publisher(url, token, interval, nodes):
    """Push this machine's node states to another explorer's /api/nodes/status."""
    target = url.rstrip('/') + '/api/nodes/status'

    def loop():
        while True:
            try:
                body = json.dumps({'token': token, 'nodes': collect_push_nodes(nodes)})
                req = urllib.request.Request(target, data=body.encode('utf-8'),
                                             headers={'Content-Type': 'application/json'})
                urllib.request.urlopen(req, timeout=10).read()
            except Exception:
                pass
            time.sleep(max(5, int(interval)))

    thread = threading.Thread(target=loop, name='qsc-status-publisher', daemon=True)
    thread.start()
    return thread


def fetch_peers(stub, aliases=None, default_alias=None, nodes=None):
    """Live peers, keyed by the connections that actually exist.

    A node remembers the address a peer *advertised*, which for a node behind
    NAT is a private one (127.0.0.1:19001) while the connection itself arrives
    from the public address with an ephemeral port. Matching only on the exact
    address therefore left real connections unlabelled and unlisted, so stats
    (authoritative) are matched by inventory IP and every stat gets a row. A
    node also lists its own advertised endpoint among its known peers, which is
    not a connection, so that one is skipped.
    """
    aliases = aliases or {}
    self_endpoints = {(node.get('endpoint') or node.get('p2p') or '')
                      for node in (nodes or []) if node.get('self')}
    node_ips = {}
    ip_owners, ip_dialer = {}, {}
    for node in nodes or []:
        endpoint = node.get('endpoint') or node.get('p2p')
        if not endpoint:
            continue
        ip = _node_ip(node)
        node_ips[endpoint] = ip
        if ip:
            ip_owners.setdefault(ip, []).append(node.get('name'))
            if node.get('dials_cloud'):
                ip_dialer[ip] = node.get('name')
    known = stub.GetKnownPeers(qsc_pb2.GetKnownPeersReq(), timeout=RPC_TIMEOUT)
    stats = list(stub.GetPeersStat(qsc_pb2.GetPeersStatReq(), timeout=RPC_TIMEOUT).peers_stat)
    rows, used = [], set()

    def emit(label, ip_text, stat):
        if stat is None:
            rows.append((_escape(label), _escape(ip_text), 'known only', '-', '-', '-'))
            return
        state = stat.node_chain_state
        rows.append((_escape(label), _escape(ip_text), 'connected',
                     _escape(state.block_number), _escape(_hex(state.header_hash)),
                     _escape(state.version)))

    def claim(ip_text, name=None):
        """Pick the live stat for an address, only when it is unambiguous."""
        free = [item for item in stats
                if _stat_ip(item) == ip_text and _stat_key(item) not in used]
        if not free:
            return None
        owners = ip_owners.get(ip_text) or []
        if name is not None:
            if ip_dialer.get(ip_text) == name or owners == [name]:
                used.add(_stat_key(free[0]))
                return free[0]
            return None
        if len(owners) <= 1:
            used.add(_stat_key(free[0]))
            return free[0]
        return None

    def take_by_host(host):
        # PeerStat carries no identity, so a connection accepted on an ephemeral
        # port can only be tied to a remembered address by its host.
        for item in stats:
            if _stat_ip(item) == host and _stat_key(item) not in used:
                used.add(_stat_key(item))
                return item
        return None

    for peer in known.known_peers:
        address = str(peer.ip)
        if address in self_endpoints:
            continue
        name = aliases.get(address)
        ip_text = node_ips.get(address) or _peer_ip(address)
        stat = None
        for item in stats:
            if '%s:%s' % (_stat_ip(item), item.port) == address and _stat_key(item) not in used:
                stat = item
                used.add(_stat_key(item))
                break
        if stat is None:
            stat = claim(ip_text, name)
        if stat is None and ':' in address:
            stat = take_by_host(address.rsplit(':', 1)[0])
        emit(_peer_label(address, aliases, default_alias), ip_text, stat)

    for item in stats:
        if _stat_key(item) in used:
            continue
        ip_text = _stat_ip(item)
        owners = ip_owners.get(ip_text) or []
        if ip_dialer.get(ip_text):
            label = '%s (NAT)' % ip_dialer[ip_text]
        elif len(owners) == 1:
            label = owners[0]
        else:
            label = '%s:%s' % (ip_text, item.port)
        used.add(_stat_key(item))
        emit(label, ip_text, item)

    return rows


def _peer_ip(address):
    return address.rsplit(':', 1)[0] if ':' in address else address


def _node_ip(node):
    endpoint = node.get('endpoint') or node.get('p2p') or ''
    return node.get('ip') or node.get('observed_ip') or _peer_ip(endpoint)


def _stat_ip(stat):
    return bytes(stat.peer_ip).decode('utf-8', 'replace')


def _stat_key(stat):
    return (bytes(stat.peer_ip), stat.port)


PUSH_STALE_SECONDS = 180


def fetch_nodes(stub, nodes, aliases=None, pushed=None):
    aliases = aliases or {}
    pushed = pushed or {}
    stats = stub.GetPeersStat(qsc_pb2.GetPeersStatReq(), timeout=RPC_TIMEOUT)
    by_addr, by_ip = {}, {}
    for item in stats.peers_stat:
        ip = bytes(item.peer_ip).decode('utf-8', 'replace')
        by_addr['%s:%s' % (ip, item.port)] = item
        by_ip.setdefault(ip, item)
    rows = []
    for node in nodes or []:
        name = node.get('name', '?')
        role = node.get('role', '')
        endpoint = node.get('endpoint') or node.get('p2p') or '-'
        ip = _node_ip(node) or '-'
        if node.get('self'):
            info = rpc_call(stub.GetNodeState, qsc_pb2.GetNodeStateReq()).info
            rows.append((name, role, ip, endpoint, 'this node', info.block_height,
                         _hex(info.block_last_hash), info.version))
            continue
        api = node.get('api')
        if api and not node.get('status'):
            channel = None
            try:
                channel = grpc.insecure_channel(api)
                info = rpc_call(qsc_pb2_grpc.PublicAPIStub(channel).GetNodeState,
                                qsc_pb2.GetNodeStateReq()).info
                rows.append((name, role, ip, endpoint, 'connected', info.block_height,
                             _hex(info.block_last_hash), info.version))
                continue
            except Exception:
                pass
            finally:
                if channel is not None:
                    channel.close()
        stat = by_addr.get(endpoint)
        if stat is None and node.get('observed_ip'):
            stat = by_ip.get(node['observed_ip'])
        if stat is None:
            stat = by_ip.get(_peer_ip(endpoint))
        if stat is not None:
            state = stat.node_chain_state
            rows.append((name, role, ip, endpoint, 'connected', state.block_number,
                         _hex(state.header_hash), state.version))
            continue
        # A local node behind NAT is invisible from here; the local explorer can
        # push its live state (see /api/nodes/status) and we show that instead.
        record = pushed.get(name)
        if record and time.time() - float(record.get('ts', 0)) <= PUSH_STALE_SECONDS:
            rows.append((name, role, ip, endpoint, record.get('state', 'local feed'),
                         record.get('height', '-'), record.get('hash', '-'),
                         record.get('version', '-')))
        else:
            rows.append((name, role, ip, endpoint, node.get('status', 'not visible'),
                         '-', '-', ''))
    return [tuple(_escape(value) for value in row) for row in rows]


def _decode_address(text):
    text = text.strip()
    if text.lower().startswith('q'):
        text = text[1:]
    address = bytes.fromhex(text)
    if len(address) not in (32, 64):
        raise ValueError('address must be 32 or 64 bytes')
    return address


def _is_loopback_host(host):
    return host in ('127.0.0.1', 'localhost', '::1')


def _port_open(host, port, timeout=0.4):
    if not _is_loopback_host(host):
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def probe_local_nodes(nodes, timeout=0.4):
    """Names of inventory nodes that run on this machine.

    A node is local when its API (or P2P) endpoint is a loopback address and
    something accepts a TCP connection there. Entries the inventory marks
    unreachable are skipped: a cloud inventory lists NATed nodes on 127.0.0.1
    placeholder ports that actually belong to the cloud node itself.
    """
    found = set()
    for node in nodes or []:
        if node.get('status'):
            continue
        for key in ('api', 'endpoint'):
            host, sep, port = str(node.get(key) or '').rpartition(':')
            if not sep or not port.isdigit():
                continue
            if _port_open(host.strip('[]'), port, timeout):
                found.add(node.get('name') or '')
                break
    return found


def fetch_finality_set(stub, local_names=None):
    """Active validator set, quorum and stake threshold, straight from the chain.

    The registry is committed under a reserved address, so it is read through
    GetAccountProof rather than a dedicated RPC; stake comes from each entry's
    address state. Both move with membership changes, so a join or leave is
    reflected on the next block.
    """
    resp = rpc_call(stub.GetAccountProof,
                    qsc_pb2.GetAccountProofReq(address=POS_REGISTRY_ADDRESS))
    registry = registry_from_value(bytes(resp.value)) if resp.found else None
    entries = []
    for entry in (registry.entries if registry is not None else []):
        address = bytes(entry.address)
        try:
            state = rpc_call(stub.GetOptimizedAddressState,
                             qsc_pb2.GetAddressStateReq(address=address)).state
            staked = int(state.staked_balance)
        except Exception:
            staked = 0
        entries.append({'key_id': entry.key_id or address_to_string(address)[:12],
                        'address': address_to_string(address),
                        'staked': staked,
                        'eligible': staked >= int(pos.MIN_STAKE)})
    eligible = [entry for entry in entries if entry['eligible']]
    total = sum(entry['staked'] for entry in eligible)
    count = len(eligible)
    names = set(local_names or ())
    local_here = [entry['key_id'] for entry in eligible if entry['key_id'] in names]
    return {
        'entries': entries,
        'active': count,
        'quorum': max(1, (2 * count + 2) // 3),
        'stake_total': total,
        'stake_needed': (2 * total + 2) // 3 if total else 0,
        'min_stake': int(pos.MIN_STAKE),
        'local': local_here,
        'height': int(resp.block_number),
    }


def fetch_staking(stub, validators, roles=None):
    """Staking state for every validator listed in the node config."""
    rows = []
    for item in validators or []:
        name = item.get('id') or ''
        row = {'name': name or '-', 'role': (roles or {}).get(name, 'validator'),
               'address': item.get('address', ''), 'error': ''}
        try:
            address = _decode_address(item.get('address', ''))
            info = rpc_call(stub.GetStakingInfo,
                            qsc_pb2.GetStakingInfoReq(address=address))
            state = rpc_call(stub.GetOptimizedAddressState,
                             qsc_pb2.GetAddressStateReq(address=address)).state
            staked = int(info.staked_balance)
            minimum = int(info.min_stake)
            row.update({
                'balance': _qsc(state.balance),
                'staked': _qsc(staked),
                'staked_shor': staked,
                'min_stake': _qsc(minimum),
                'unbonding': _qsc(info.unbonding_balance),
                'unbonding_height': int(info.unbonding_height),
                'pending_reward': _qsc(info.pending_reward),
                'unbonding_blocks': int(info.unbonding_blocks),
                'address': address_to_string(address),
            })
            if not info.activated:
                row['status'] = 'staking not active'
            elif staked >= minimum and staked > 0:
                row['status'] = 'bonded'
            elif staked > 0:
                row['status'] = 'below minimum'
            else:
                row['status'] = 'not staked'
            if int(info.unbonding_balance) and int(info.unbonding_height):
                row['status'] += ', %s unbonding' % _qsc(info.unbonding_balance)
        except Exception as exc:
            row['error'] = str(exc)
            for key in ('balance', 'staked', 'min_stake', 'unbonding',
                        'unbonding_height', 'pending_reward', 'status'):
                row.setdefault(key, '-')
        rows.append(row)
    return rows


def fetch_wallet(stub, address_text):
    address = _decode_address(address_text)
    state = stub.GetOptimizedAddressState(
        qsc_pb2.GetAddressStateReq(address=address), timeout=RPC_TIMEOUT).state
    return {
        'address': 'q' + address.hex(),
        'balance': _qsc(state.balance),
        'nonce': state.nonce,
        'staked': _qsc(state.staked_balance),
        'unbonding': _qsc(state.unbonding_balance),
        'unbonding_height': state.unbonding_height,
        'tx_count': state.transaction_hash_count,
    }


def fetch_richlist(stub, limit=100, max_accounts=5000):
    after = b''
    accounts = []
    while len(accounts) < max_accounts:
        page = rpc_call(stub.GetStateSnapshot,
            qsc_pb2.GetStateSnapshotReq(after=after, limit=1000), timeout=RPC_TIMEOUT)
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
    return [('q' + address, _qsc(balance)) for balance, address in accounts[:limit]]


RPC_TIMEOUT = int(os.environ.get('QSC_RPC_TIMEOUT', '60'))
RPC_RETRIES = int(os.environ.get('QSC_RPC_RETRIES', '3'))
TRANSIENT_RPC = {grpc.StatusCode.DEADLINE_EXCEEDED, grpc.StatusCode.UNAVAILABLE,
                 grpc.StatusCode.RESOURCE_EXHAUSTED}


def rpc_call(fn, *args, **kwargs):
    kwargs.setdefault('timeout', RPC_TIMEOUT)
    last = None
    for attempt in range(RPC_RETRIES):
        try:
            return fn(*args, **kwargs)
        except grpc.RpcError as exc:
            last = exc
            if exc.code() not in TRANSIENT_RPC:
                raise
            if attempt + 1 < RPC_RETRIES:
                time.sleep(0.75 * (attempt + 1))
    raise last


def create_app(stub, refresh_seconds=5, wallet_dir=None, allow_wallet_create=False,
               peer_aliases=None, peer_default_alias=None, consensus_mode='unknown',
               nodes=None, push_token=None, validators=None):
    app = Flask(__name__)
    pushed_nodes = {}
    pushed_lock = threading.Lock()
    node_aliases = {}
    for node in nodes or []:
        endpoint = node.get('endpoint') or node.get('p2p')
        if endpoint and node.get('name'):
            node_aliases[endpoint] = node['name']
    node_aliases.update(peer_aliases or {})
    peer_aliases = node_aliases
    role_by_name = {}
    for node in nodes or []:
        if node.get('name'):
            role_by_name[node['name']] = node.get('role', 'node')
    # Staking manages the validators that share this machine with the explorer,
    # detected by probing their loopback API ports; remote validators never get
    # a staking form.
    local_cache = {'ts': 0.0, 'names': set()}
    local_lock = threading.Lock()

    def local_node_names():
        with local_lock:
            if time.time() - local_cache['ts'] > 10.0:
                try:
                    local_cache['names'] = probe_local_nodes(nodes)
                except Exception:
                    local_cache['names'] = set()
                local_cache['ts'] = time.time()
            return set(local_cache['names'])

    def managed_validators():
        names = local_node_names()
        extra = set()
        for node in nodes or []:
            if (node.get('name') or '') not in names or not node.get('address'):
                continue
            try:
                extra.add(_decode_address(node['address']).hex())
            except (TypeError, ValueError):
                pass
        managed = []
        for item in validators or []:
            try:
                raw = _decode_address(str(item.get('address', '')))
            except (TypeError, ValueError):
                continue
            if (item.get('id') or '') in names or raw.hex() in extra:
                managed.append({'id': item.get('id') or '',
                                'address': address_to_string(raw)})
        return managed
    csrf_token = secrets.token_urlsafe(32)
    wallet_dir = Path(wallet_dir or os.path.expanduser('~/.qsc-dashboard-wallets'))
    wallet_path = wallet_dir / 'wallet.json'
    richlist_cache = {'ts': 0.0, 'rows': []}
    richlist_lock = threading.Lock()

    @app.route('/')
    def index():
        try:
            data = fetch_stats(stub, consensus_mode)
        except Exception as exc:
            data = {'error': 'RPC unavailable: %s' % exc, 'state': 'ERROR', 'synced': False,
                    'network_id': '-', 'version': '-', 'height': '-', 'finalized_height': '-',
                    'finality_lag': '-', 'connections': '-', 'known_peers': '-', 'uptime': '-',
                    'block_reward': '-', 'base_fee': '-', 'tx_pool': '-', 'state_size': '-',
                    'difficulty': '-', 'hash_rate': '-', 'last_block_hash': '-',
                    'height_points': '', 'difficulty_points': '', 'hash_points': '',
                    'time_points': '', 'updated': '-', 'block_time_mean': '-',
                    'block_time_sd': '-', 'total_supply': '-', 'emitted': '-', 'epoch': '-',
                    'network_uptime': '-', 'tps': '-', 'tps_points': '', 'tps_last': '-',
                    'consensus': consensus_mode}
        return _layout('status', refresh_seconds, _status_body(data))

    @app.route('/api/nodes/status', methods=['POST'])
    def api_nodes_status():
        if not push_token:
            return jsonify({'error': 'node status push is disabled'}), 503
        payload = request.get_json(silent=True) or {}
        if not hmac.compare_digest(str(payload.get('token', '')), push_token):
            return jsonify({'error': 'bad token'}), 403
        incoming = payload.get('nodes')
        if not isinstance(incoming, dict):
            return jsonify({'error': 'nodes must be an object'}), 400
        now = time.time()
        with pushed_lock:
            for name, record in incoming.items():
                if isinstance(record, dict) and isinstance(name, str):
                    entry = dict(record)
                    entry['ts'] = now
                    pushed_nodes[name] = entry
        return jsonify({'ok': True, 'accepted': len(incoming)})

    @app.route('/api/stats')
    def api_stats():
        try:
            return jsonify(fetch_stats(stub, consensus_mode))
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
            sections = []
            if nodes:
                with pushed_lock:
                    pushed_snapshot = dict(pushed_nodes)
                sections.append('<h2>Nodes</h2>' + _table(
                    ('Node', 'Role', 'IP', 'P2P', 'Status', 'Height', 'Last block', 'Version'),
                    fetch_nodes(stub, nodes, peer_aliases, pushed_snapshot)))
            sections.append('<h2>Peers</h2>' + _table(
                ('Peer', 'IP', 'Status', 'Height', 'Last block', 'Version'),
                fetch_peers(stub, peer_aliases, peer_default_alias, nodes)))
            body = ''.join(sections)
        except Exception as exc:
            body = '<div class="banner">%s</div>' % _escape(exc)
        return _layout('peers', refresh_seconds, body)

    @app.route('/richlist')
    def richlist():
        with richlist_lock:
            rows = list(richlist_cache['rows'])
        if rows:
            body = '<h2>Rich list</h2>' + _table(
                ('Rank', 'Address', 'Balance'), [
                    (index + 1, _escape(address), _escape(balance))
                    for index, (address, balance) in enumerate(rows)])
            refresh = 0
        else:
            body = ('<div class="panel empty">Building the rich list. '
                    'This page will refresh automatically in a few seconds.</div>')
            refresh = 5
        return _layout('richlist', refresh, body)

    @app.route('/staking')
    def staking():
        rows = fetch_staking(stub, managed_validators(), role_by_name)
        if rows:
            table = _table(
                ('Validator', 'Role', 'Address', 'Balance', 'Staked', 'Min stake',
                 'Unbonding', 'Ready at', 'Pending reward', 'Status'), [
                    (_escape(row['name']), _escape(row['role']),
                     '<span class="hash">%s</span>' % _escape(row['address']),
                     _escape(row['balance']), _escape(row['staked']),
                     _escape(row['min_stake']), _escape(row['unbonding']),
                     _escape(row['unbonding_height']), _escape(row['pending_reward']),
                     '<span class="muted">%s</span>' % _escape(row['error'] or row['status']))
                    for row in rows])
            options = ''.join(
                '<option value="%s" data-name="%s" data-staked="%.4f">%s%s</option>' % (
                    _escape(row['address']), _escape(row['name']),
                    (row.get('staked_shor') or 0) / 1e9, _escape(row['name']),
                    (' - ' + _escape(row['role'])) if row['role'] else '') for row in rows)
            hint = ('Minimum stake %s; an unstaked amount stays unbonding for %d blocks '
                    'before it can be withdrawn.' % (_escape(rows[0].get('min_stake', '-')),
                                                    rows[0].get('unbonding_blocks', 0)))
        else:
            table = ('<div class="panel empty">No node listed in the inventory is '
                     'running on this machine (a loopback API port that answers). '
                     'Start the nodes here, or run the explorer next to them, to '
                     'manage staking.</div>')
            options = ''
            hint = ''
        form = ('<div class="section-head"><h2>Stake, unstake or withdraw</h2>'
                '<p>%s</p></div>'
                '<form class="lookup form-grid" id="staking-form">'
                '<div class="field"><label for="staking-node">Local node</label>'
                '<select id="staking-node">%s</select></div>'
                '<div class="field"><label for="staking-action">Action</label>'
                '<select id="staking-action">'
                '<option value="stake">Stake (bond QSC)</option>'
                '<option value="unstake">Unstake (start unbonding)</option>'
                '<option value="withdraw">Withdraw (after unbonding)</option>'
                '</select></div>'
                '<div class="field full"><label for="staking-key">Validator key (pos-*.json)</label>'
                '<input id="staking-key" type="file" accept=".json,application/json">'
                '<small class="muted">Read in your browser and used to sign here; '
                'it is never uploaded.</small></div>'
                '<div class="field"><label for="staking-amount">Amount (QSC)</label>'
                '<input id="staking-amount" placeholder="10000.00"></div>'
                '<div class="field"><label for="staking-fee">Fee (QSC)</label>'
                '<input id="staking-fee" placeholder="Optional"></div>'
                '<button type="submit">Sign &amp; send</button></form>'
                '<div id="staking-result" class="muted"></div>'
                '<div id="staking-hint" class="muted"></div>' % (hint, options))
        try:
            finality = fetch_finality_set(stub, local_node_names())
        except Exception as exc:
            finality = {'error': str(exc)}
        if finality.get('error'):
            health = ('<div class="panel empty">Finality data unavailable: %s</div>'
                      % _escape(finality['error']))
        else:
            remote = finality['active'] - len(finality['local'])
            if remote >= finality['quorum']:
                verdict = 'quorum is still reachable (%d remote of %d needed)' % (
                    remote, finality['quorum'])
            else:
                verdict = ('quorum needs this machine: %d local of %d votes, '
                           '%d remote' % (len(finality['local']), finality['active'], remote))
            health = _table(('Field', 'Value'), [
                ('Active validators', '%d bonded of %d registered' % (
                    finality['active'], len(finality['entries']))),
                ('Votes needed', '%d of %d' % (finality['quorum'], finality['active'])),
                ('Bonded stake', _escape(_qsc(finality['stake_total']))),
                ('Stake needed to finalize', _escape(_qsc(finality['stake_needed']))),
                ('Minimum stake per validator', _escape(_qsc(finality['min_stake']))),
                ('On this machine', '%d (%s)' % (
                    len(finality['local']), _escape(', '.join(finality['local']) or 'none'))),
                ('Without this machine', _escape(verdict)),
                ('Offline validators', 'stop counting after %d blocks without a '
                 'block of their own' % int(pos.LIVE_WINDOW_BLOCKS)),
            ])
        body = ('<div class="section-head"><h2>Finality health</h2>'
                '<p>The validator set and quorum come from the on-chain registry, so '
                'they follow validators joining or leaving. Once the live-set rule '
                'is active, a validator that produces no block for the whole '
                'liveness window is left out of the quorum denominator, so the '
                'running validators can keep finalizing while it is down.</p></div>' +
                health +
                '<div class="section-head"><h2>Local nodes</h2>'
                '<p>Staking state of the nodes on this machine. Remote validators '
                'are listed on the Peers page only.</p></div>' +
                table)
        if rows:
            set_json = json.dumps({'active': finality.get('active', 0),
                                   'quorum': finality.get('quorum', 0),
                                   'min_stake': finality.get('min_stake', 0) / 1e9,
                                   'local': finality.get('local', [])})
            body += ('<div class="section-head"><h2>Bonded vs minimum</h2>'
                     '<p>Only addresses at or above the minimum stake are counted for '
                     'finality.</p></div>'
                     '<div class="card">' + form + '</div>'
                     '<script>window.QSC_FINALITY=' + set_json + ';</script>'
                     '<script src="/assets/qsc_pq.js"></script>'
                     '<script src="/assets/sphincs.js"></script>'
                     '<script>' + STAKING_JS + '</script>')
        return _layout('staking', 0, body)

    @app.route('/api/staking/prepare', methods=['POST'])
    def staking_prepare():
        try:
            data = request.get_json(force=True) or {}
            action = str(data.get('action', 'stake')).strip().lower()
            tx_class = {'stake': StakeTransaction, 'unstake': UnstakeTransaction,
                        'withdraw': WithdrawStakeTransaction}.get(action)
            if tx_class is None:
                raise ValueError('unknown staking action: %s' % action)
            pk = bytes.fromhex(str(data.get('pk', '')))
            if len(pk) not in (1312, 1952, 2592):
                raise ValueError('unsupported public key size')
            amount = int(data.get('amount', 0))
            fee = int(data.get('fee', 0))
            if amount <= 0:
                raise ValueError('amount must be positive')
            if fee < 0:
                raise ValueError('fee must be >= 0')
            from_addr = stateless_address_from_pk(pk)
            if address_to_string(from_addr) not in {item['address']
                                                    for item in managed_validators()}:
                raise ValueError('that validator does not run on this machine')
            given_from = data.get('from')
            if given_from and address_from_string(str(given_from)) != from_addr:
                raise ValueError('selected validator does not match the loaded key')
            state = rpc_call(stub.GetOptimizedAddressState,
                             qsc_pb2.GetAddressStateReq(address=from_addr)).state
            info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=RPC_TIMEOUT).info
            base_fee = int(getattr(info, 'base_fee', 0) or 0)

            def build(fee_amount):
                if action == 'stake':
                    return tx_class.create(pk, amount, fee_amount,
                                           pending_flush=int(state.pending_reward))
                return tx_class.create(pk, amount, fee_amount)

            tx = build(fee)
            if base_fee and int(tx.fee) < base_fee * int(tx.size):
                tx = build(base_fee * int(tx.size))
            tx._data.nonce = int(state.nonce) + 1
            height = int(info.block_height) + 1
            chain_id = chainid.signing_chain_id(height)
            signable = tx.get_signable_hash(chain_id)
            return jsonify({
                'tx': base64.b64encode(tx.pbdata.SerializeToString()).decode('ascii'),
                'hash': signable.hex(),
                'action': action,
                'from': address_to_string(from_addr),
                'nonce': int(tx.nonce),
                'fee': int(tx.fee),
                'size': int(tx.size),
                'base_fee': base_fee,
                'balance': int(state.balance),
                'staked': int(state.staked_balance),
                'unbonding': int(state.unbonding_balance),
                'unbonding_height': int(state.unbonding_height),
            })
        except Exception as exc:
            return jsonify({'error': str(exc)}), 400

    @app.route('/api/staking/submit', methods=['POST'])
    def staking_submit():
        try:
            data = request.get_json(force=True) or {}
            pb = qsc_pb2.Transaction()
            pb.ParseFromString(base64.b64decode(str(data.get('tx', ''))))
            tx = Transaction.from_pbdata(pb)
            tx._data.signature = bytes.fromhex(str(data.get('signature', '')))
            info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=RPC_TIMEOUT).info
            height = int(info.block_height) + 1
            chain_id = chainid.signing_chain_id(height)
            tx._data.transaction_hash = tx.generate_txhash(chain_id)
            resp = rpc_call(stub.PushTransaction,
                            qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata))
            code = qsc_pb2.PushTransactionResp.ResponseCode.Name(resp.error_code)
            return jsonify({'code': code, 'description': resp.error_description,
                            'txhash': bytes(resp.tx_hash).hex(),
                            'amount': int(tx.amount)})
        except Exception as exc:
            return jsonify({'error': str(exc)}), 400

    @app.route('/wallet')
    def wallet():
        address = request.args.get('address', '')
        lookup = ('<div class="section-head"><h2>Look up an address</h2>'
                  '<p>Check balance, stake and transaction activity.</p></div>'
                  '<form class="lookup form-grid" method="get">'
                  '<div class="field full"><label for="wallet-address">Q address or hex</label>'
                  '<input id="wallet-address" name="address" placeholder="Q..." value="%s"></div>'
                  '<button type="submit">Look up</button></form>' % _escape(address))
        if address:
            try:
                info = fetch_wallet(stub, address)
                lookup += _table(('Field', 'Value'), [
                    ('Address', _escape(info['address'])),
                    ('Balance', _escape(info['balance'])),
                    ('Nonce', _escape(info['nonce'])),
                    ('Staked', _escape(info['staked'])),
                    ('Unbonding', _escape(info['unbonding'])),
                    ('Unbonding height', _escape(info['unbonding_height'])),
                    ('Transaction count', _escape(info['tx_count'])),
                ])
            except Exception as exc:
                lookup += '<div class="banner">%s</div>' % _escape(exc)

        create = ('<div class="section-head"><h2>Create wallet</h2>'
                  '<p>Generates a wallet and downloads it. It is not stored on the server.</p></div>')
        if allow_wallet_create:
            create += ('<form class="lookup form-grid" method="post" action="/wallet/create">'
                       '<div class="field"><label for="create-scheme">Signature scheme</label>'
                       '<select id="create-scheme" name="scheme">%s</select></div>'
                       '<div class="field"><label for="create-passphrase">Passphrase (optional)</label>'
                       '<input id="create-passphrase" type="password" name="passphrase" '
                       'placeholder="Encrypt the wallet file"></div>'
                       '<input type="hidden" name="csrf" value="%s">'
                       '<button type="submit">Create &amp; download</button></form>'
                       '<p class="muted">Back up the downloaded file and passphrase.</p>' % (
                           ''.join('<option value="%s">%s</option>' % (scheme, scheme)
                                   for scheme in CREATE_SCHEMES),
                           csrf_token))
        else:
            create += ('<div class="banner">Wallet creation is disabled. Restart qsc-dashboard '
                       'with <code>--allow-wallet-create</code> to enable it.</div>')

        import_wallet = ('<div class="section-head"><h2>Import wallet</h2>'
                         '<p>Parsed in your browser; keys are never uploaded or stored.</p></div>'
                         '<label class="file-drop" for="wallet-import">'
                         '<input type="file" id="wallet-import" accept=".json,application/json">'
                         '<span>Choose a wallet.json file</span></label>'
                         '<div class="field"><label for="wallet-import-passphrase">Wallet passphrase (encrypted files only)</label>'
                         '<input id="wallet-import-passphrase" type="password" autocomplete="off" '
                         'placeholder="Leave blank for unencrypted wallets"></div>'
                         '<div class="or-divider"><span>or import a private key</span></div>'
                         '<div class="field"><label for="wallet-private-key">Secret key (hex)</label>'
                         '<textarea id="wallet-private-key" rows="3" spellcheck="false" '
                         'autocomplete="off" placeholder="Paste the hex secret key (hexseed)"></textarea></div>'
                         '<button class="btn" id="wallet-private-key-import" type="button">'
                         'Import private key</button>'
                         '<div id="wallet-private-key-result" class="muted"></div>'
                         '<div id="wallet-import-result"></div>'
                         '<script src="/assets/wallet_crypto.js"></script>'
                         '<script src="/assets/sphincs.js"></script>'
                         '<script>' + WALLET_IMPORT_JS + '</script>'
                         '<script>' + WALLET_PRIVATE_KEY_JS + '</script>')

        transfer = ('<div class="section-head"><h2>Transfer</h2>'
                    '<p>Sign &amp; send from an imported ML-DSA or SLH-DSA wallet. Signing happens in your browser.</p></div>'
                    '<form class="lookup form-grid" id="transfer-form">'
                    '<div class="field"><label for="transfer-address">From address</label>'
                    '<select id="transfer-address"></select></div>'
                    '<div class="field"><label for="transfer-to">Recipient</label>'
                    '<input id="transfer-to" placeholder="Q..."></div>'
                    '<div class="field"><label for="transfer-amount">Amount (QSC)</label>'
                    '<input id="transfer-amount" placeholder="0.00"></div>'
                    '<div class="field"><label for="transfer-fee">Fee (QSC)</label>'
                    '<input id="transfer-fee" placeholder="Optional"></div>'
                    '<div class="field"><label for="transfer-passphrase">Wallet passphrase (encrypted)</label>'
                    '<input id="transfer-passphrase" type="password" autocomplete="off" '
                    'placeholder="Only for encrypted wallets"></div>'
                    '<button type="submit">Sign &amp; send</button></form>'
                    '<div id="transfer-result" class="muted"></div>'
                    '<script src="/assets/qsc_pq.js"></script>'
                    '<script>' + WALLET_TRANSFER_JS + '</script>')

        tabs = ('<div class="wallet-tabs" role="tablist">'
                '<button class="wallet-tab active" type="button" data-wallet-tab="lookup">Look up</button>'
                '<button class="wallet-tab" type="button" data-wallet-tab="create">Create</button>'
                '<button class="wallet-tab" type="button" data-wallet-tab="import">Import</button>'
                '<button class="wallet-tab" type="button" data-wallet-tab="transfer">Transfer</button>'
                '</div>')
        body = (tabs +
                '<div class="wallet-panes">'
                '<section class="card wallet-pane active" data-wallet-pane="lookup">' + lookup + '</section>'
                '<section class="card wallet-pane" data-wallet-pane="create">' + create + '</section>'
                '<section class="card wallet-pane" data-wallet-pane="import">' + import_wallet + '</section>'
                '<section class="card wallet-pane" data-wallet-pane="transfer">' + transfer + '</section>'
                '</div>'
                '<script>' + WALLET_TABS_JS + '</script>')
        return _layout('wallet', 0, body)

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
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, 'wallet.json')
                wallet = Wallet(path)
                wallet.add_new_address(0, scheme)
                if passphrase:
                    wallet.encrypt(passphrase)
                wallet.save()
                with open(path, 'rb') as wallet_file:
                    payload = wallet_file.read()
        except Exception as exc:
            return _layout('wallet', 0,
                           '<div class="banner">Wallet creation failed: %s</div>'
                           % _escape(exc)), 500
        filename = 'qsc-wallet-%s.json' % datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
        return Response(payload, mimetype='application/json',
                        headers={'Content-Disposition': 'attachment; filename="%s"' % filename,
                                 'Cache-Control': 'no-store'})

    @app.route('/api/transfer/prepare', methods=['POST'])
    def transfer_prepare():
        try:
            data = request.get_json(force=True) or {}
            pk = bytes.fromhex(str(data.get('pk', '')))
            if len(pk) not in (64, 1312, 1952, 2592):
                raise ValueError('unsupported public key size')
            to_addr = address_from_string(str(data.get('to', '')))
            amount = int(data.get('amount', 0))
            fee = int(data.get('fee', 0))
            if amount <= 0:
                raise ValueError('amount must be positive')
            if fee < 0:
                raise ValueError('fee must be >= 0')
            from_addr = stateless_address_from_pk(pk)
            given_from = data.get('from')
            if given_from and address_from_string(str(given_from)) != from_addr:
                raise ValueError('from address does not match the public key')
            info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=RPC_TIMEOUT).info
            base_fee = int(getattr(info, 'base_fee', 0) or 0)
            req = qsc_pb2.TransferCoinsReq(master_addr=b'', addresses_to=[to_addr],
                                           amounts=[amount], fee=fee,
                                           message_data=b'', xmss_pk=pk)
            resp = rpc_call(stub.TransferCoins, req)
            tx = Transaction.from_pbdata(resp.extended_transaction_unsigned.tx)
            if base_fee and int(tx.fee) < base_fee * int(tx.size):
                req.fee = base_fee * int(tx.size)
                resp = stub.TransferCoins(req, timeout=RPC_TIMEOUT)
                tx = Transaction.from_pbdata(resp.extended_transaction_unsigned.tx)
            state = rpc_call(stub.GetAddressState,
                             qsc_pb2.GetAddressStateReq(address=from_addr)).state
            tx._data.nonce = int(state.nonce) + 1
            height = int(info.block_height) + 1
            chain_id = chainid.signing_chain_id(height)
            signable = tx.get_signable_hash(chain_id)
            return jsonify({
                'tx': base64.b64encode(tx.pbdata.SerializeToString()).decode('ascii'),
                'hash': signable.hex(),
                'from': address_to_string(from_addr),
                'nonce': int(tx.nonce),
                'fee': int(tx.fee),
                'size': int(tx.size),
                'base_fee': base_fee,
            })
        except Exception as exc:
            return jsonify({'error': str(exc)}), 400

    @app.route('/api/transfer/submit', methods=['POST'])
    def transfer_submit():
        try:
            data = request.get_json(force=True) or {}
            pb = qsc_pb2.Transaction()
            pb.ParseFromString(base64.b64decode(str(data.get('tx', ''))))
            tx = Transaction.from_pbdata(pb)
            tx._data.signature = bytes.fromhex(str(data.get('signature', '')))
            info = stub.GetNodeState(qsc_pb2.GetNodeStateReq(), timeout=RPC_TIMEOUT).info
            height = int(info.block_height) + 1
            chain_id = chainid.signing_chain_id(height)
            tx._data.transaction_hash = tx.generate_txhash(chain_id)
            resp = rpc_call(stub.PushTransaction,
                            qsc_pb2.PushTransactionReq(transaction_signed=tx.pbdata))
            code = qsc_pb2.PushTransactionResp.ResponseCode.Name(resp.error_code)
            return jsonify({'code': code, 'description': resp.error_description,
                            'txhash': bytes(resp.tx_hash).hex()})
        except Exception as exc:
            return jsonify({'error': str(exc)}), 400

    @app.route('/favicon.ico')
    def favicon():
        return Response(status=204)


    @app.route('/assets/qsc_pq.js')
    def qsc_pq_js():
        asset = Path(__file__).resolve().with_name('dashboard_assets') / 'qsc_pq.js'
        if not asset.is_file():
            return Response('/* missing qsc_pq.js */', status=404,
                            mimetype='application/javascript')
        return Response(asset.read_bytes(), mimetype='application/javascript',
                        headers={'Cache-Control': 'public, max-age=86400'})


    @app.route('/assets/sphincs.js')
    def sphincs_js():
        asset = Path(__file__).resolve().with_name('dashboard_assets') / 'sphincs.js'
        if not asset.is_file():
            return Response('/* missing sphincs.js */', status=404,
                            mimetype='application/javascript')
        return Response(asset.read_bytes(), mimetype='application/javascript',
                        headers={'Cache-Control': 'public, max-age=86400'})


    @app.route('/assets/wallet_crypto.js')
    def wallet_crypto_js():
        asset = Path(__file__).resolve().with_name('dashboard_assets') / 'wallet_crypto.js'
        if not asset.is_file():
            return Response('/* missing wallet_crypto.js */', status=404,
                            mimetype='application/javascript')
        return Response(asset.read_bytes(), mimetype='application/javascript',
                        headers={'Cache-Control': 'public, max-age=86400'})


    @app.route('/api/wallet/addresses', methods=['POST'])
    def wallet_addresses():
        try:
            data = request.get_json(force=True) or {}
            addresses = data.get('addresses') or []
            if not isinstance(addresses, list):
                raise ValueError('addresses must be a list')
            results = []
            for value in addresses[:200]:
                try:
                    results.append(fetch_wallet(stub, str(value)))
                except Exception as exc:
                    results.append({'address': str(value), 'error': str(exc)})
            return jsonify({'results': results})
        except Exception as exc:
            return jsonify({'error': str(exc)}), 400


    @app.route('/api/wallet/address-from-pk', methods=['POST'])
    def wallet_address_from_pk():
        try:
            data = request.get_json(force=True) or {}
            pk = bytes.fromhex(str(data.get('pk', '')))
            if len(pk) not in (64, 1312, 1952, 2592):
                raise ValueError('unsupported public-key length')
            return jsonify({'address': address_to_string(stateless_address_from_pk(pk))})
        except Exception as exc:
            return jsonify({'error': str(exc)}), 400


    def _warm_richlist():
        while True:
            try:
                rows = fetch_richlist(stub)
                with richlist_lock:
                    richlist_cache['rows'] = rows
                    richlist_cache['ts'] = time.time()
            except Exception:
                pass
            time.sleep(300)

    threading.Thread(target=_warm_richlist, daemon=True).start()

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
    parser.add_argument('--peer-alias', action='append', default=[],
                        help='ADDR=LABEL, e.g. 127.0.0.1:20101=local-b 192.168.68.104:20101')
    parser.add_argument('--peer-default-alias', default=None,
                        help='label for unmatched 127.0.0.1 tunnel peers')
    parser.add_argument('--config', default=None,
                        help='node config.yml used to label the consensus mode')
    parser.add_argument('--nodes', default=os.environ.get('QSC_NODES_FILE', '/etc/qsc-nodes.yml'),
                        help='YAML/JSON node inventory to list on the Peers page')
    parser.add_argument('--publish-to', default=None,
                        help='push local node states to this explorer URL, e.g. http://host:8080')
    parser.add_argument('--publish-token', default=os.environ.get('QSC_NODES_PUSH_TOKEN'),
                        help='shared token for POST /api/nodes/status')
    parser.add_argument('--publish-interval', type=int, default=30,
                        help='seconds between pushes (default 30)')
    return parser.parse_args()


def main():
    args = parse_arguments()
    from qsc.core.misc.grpc_config import channel
    channel = channel('%s:%d' % (args.rpc_host, args.rpc_port))
    consensus_mode = 'unknown'
    validators = []
    if args.config:
        try:
            with open(os.path.expanduser(args.config)) as config_file:
                node_config = yaml.safe_load(config_file) or {}
            if node_config.get('pos_enabled'):
                consensus_mode = 'PoS (validator)'
            else:
                consensus_mode = 'PoS (follower)'
            for entry in node_config.get('pos_validators') or []:
                if isinstance(entry, dict) and entry.get('address'):
                    validators.append({'id': entry.get('key_id') or '',
                                       'address': entry['address']})
        except (OSError, yaml.YAMLError):
            pass
    nodes = []
    if args.nodes:
        try:
            with open(os.path.expanduser(args.nodes)) as nodes_file:
                loaded = yaml.safe_load(nodes_file) or []
            nodes = loaded.get('nodes', []) if isinstance(loaded, dict) else loaded
        except (OSError, yaml.YAMLError):
            nodes = []
    aliases = {}
    for item in args.peer_alias:
        if '=' in item:
            address, label = item.split('=', 1)
            aliases[address] = label
    app = create_app(qsc_pb2_grpc.PublicAPIStub(channel), args.refresh,
                     wallet_dir=args.wallet_dir,
                     allow_wallet_create=args.allow_wallet_create,
                     peer_aliases=aliases,
                     peer_default_alias=args.peer_default_alias,
                     consensus_mode=consensus_mode,
                     nodes=nodes,
                     push_token=args.publish_token,
                     validators=validators)
    if args.publish_to:
        if not args.publish_token:
            raise SystemExit('--publish-to needs --publish-token or QSC_NODES_PUSH_TOKEN')
        start_publisher(args.publish_to, args.publish_token, args.publish_interval, nodes)
    serve(app, host=args.bind, port=args.port)


if __name__ == '__main__':
    main()
