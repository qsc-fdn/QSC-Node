# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
"""Shared gRPC message limits.

Blocks can exceed gRPC's default 4 MiB receive limit once a block contains
many post-quantum signatures. Keep the limit above the consensus block budget
for both node servers and client channels.
"""

MAX_GRPC_MESSAGE_BYTES = 32 * 1024 * 1024

SERVER_OPTIONS = (
    ('grpc.max_send_message_length', MAX_GRPC_MESSAGE_BYTES),
    ('grpc.max_receive_message_length', MAX_GRPC_MESSAGE_BYTES),
)

CHANNEL_OPTIONS = (
    ('grpc.max_send_message_length', MAX_GRPC_MESSAGE_BYTES),
    ('grpc.max_receive_message_length', MAX_GRPC_MESSAGE_BYTES),
)


def channel(target):
    import grpc
    import os
    ca_path = os.environ.get('QSC_GRPC_TLS_CA')
    token = os.environ.get('QSC_GRPC_AUTH_TOKEN')
    if token and not ca_path:
        raise ValueError('QSC_GRPC_AUTH_TOKEN requires QSC_GRPC_TLS_CA')
    if ca_path:
        with open(ca_path, 'rb') as ca_file:
            credentials = grpc.ssl_channel_credentials(root_certificates=ca_file.read())
        options = list(CHANNEL_OPTIONS)
        server_name = os.environ.get('QSC_GRPC_TLS_SERVER_NAME')
        if server_name:
            options.append(('grpc.ssl_target_name_override', server_name))
        if token:
            credentials = grpc.composite_channel_credentials(
                credentials, grpc.access_token_call_credentials(token))
        return grpc.secure_channel(target, credentials, options=options)
    return grpc.insecure_channel(target, options=CHANNEL_OPTIONS)
