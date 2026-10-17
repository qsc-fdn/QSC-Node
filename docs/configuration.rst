.. _configuration:

Configuration
=============

Configuration is loaded from ``~/.qsc/config.yml`` (YAML). Any setting not
present in the YAML file falls back to the defaults defined in
``src/qsc/core/config.py``.

Network
-------

The default peer list is empty. Add known peers to ``config.yml`` under
``peer_list``::

    peer_list:
      - 1.2.3.4
      - 5.6.7.8

API ports
---------

+---------------+-----------+----------+
| API           | Port      | Enabled  |
+===============+===========+==========+
| Public        | 19009     | yes      |
| Admin         | 19008     | no       |
| Mining        | 19007     | no       |
| Debug         | 52134     | no       |
| Wallet        | 19010     | no       |
+---------------+-----------+----------+

Each API has ``enabled``, ``host``, ``port``, ``threads`` and
``max_concurrent_rpc`` settings in ``config.yml``.

Wallet daemon
-------------

The wallet daemon connects to the public API server (default
``127.0.0.1:19009``). Configure ``public_api_server`` in ``config.yml`` if the
API runs on a different host or port.
