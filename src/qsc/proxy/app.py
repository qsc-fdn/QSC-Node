# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import base64

from flask import Flask, Response, request
from google.protobuf.descriptor import FieldDescriptor
from google.protobuf.json_format import MessageToJson
from jsonrpc.backend.flask import JSONRPCAPI

from qsc.generated import qsc_pb2
from qsc.proxy.jsonrpc import register_methods


def _is_hex(text: str) -> bool:
    if not text or len(text) % 2:
        return False
    try:
        bytes.fromhex(text)
    except ValueError:
        return False
    return True


def _parse_bytes(raw: str) -> bytes:
    """Decode a bytes query value from base64 or prefixed hex.

    Hex is accepted with a ``0x`` prefix, or with the ``Q``/``q`` address
    prefix when the rest is even-length hex. Any other value is base64, which
    is how protobuf JSON encodes bytes. Plain hex works only as a fallback
    when the value is not valid base64.
    """
    text = str(raw).strip()
    if text[:2].lower() == '0x':
        try:
            return bytes.fromhex(text[2:])
        except ValueError:
            raise ValueError('invalid bytes value')
    if text[:1] in ('Q', 'q') and _is_hex(text[1:]):
        return bytes.fromhex(text[1:])
    try:
        return base64.b64decode(text, validate=True)
    except Exception:
        pass
    if _is_hex(text):
        return bytes.fromhex(text)
    raise ValueError('invalid bytes value')


def _parse_bool(raw: str) -> bool:
    text = str(raw).strip().lower()
    if text in ('1', 'true', 'yes'):
        return True
    if text in ('0', 'false', 'no'):
        return False
    raise ValueError('invalid boolean value')


def _is_repeated(field) -> bool:
    repeated = getattr(field, 'is_repeated', None)
    if repeated is not None:
        return bool(repeated)
    return getattr(field, 'label', None) == FieldDescriptor.LABEL_REPEATED


def _set_query_arg(api_request, field, raw: str) -> None:
    if _is_repeated(field):
        raise ValueError('repeated argument %s is not supported in the REST route'
                         % field.name)
    if field.type == FieldDescriptor.TYPE_BYTES:
        setattr(api_request, field.name, _parse_bytes(raw))
    elif field.type == FieldDescriptor.TYPE_BOOL:
        setattr(api_request, field.name, _parse_bool(raw))
    elif field.type == FieldDescriptor.TYPE_STRING:
        setattr(api_request, field.name, str(raw))
    elif field.type in (FieldDescriptor.TYPE_INT32, FieldDescriptor.TYPE_INT64,
                        FieldDescriptor.TYPE_SINT32, FieldDescriptor.TYPE_SINT64,
                        FieldDescriptor.TYPE_SFIXED32, FieldDescriptor.TYPE_SFIXED64,
                        FieldDescriptor.TYPE_UINT32, FieldDescriptor.TYPE_UINT64,
                        FieldDescriptor.TYPE_FIXED32, FieldDescriptor.TYPE_FIXED64):
        setattr(api_request, field.name, int(raw))
    elif field.type in (FieldDescriptor.TYPE_FLOAT, FieldDescriptor.TYPE_DOUBLE):
        setattr(api_request, field.name, float(raw))
    else:
        raise ValueError('argument %s is not supported in the REST route' % field.name)


def create_app(clients, payments):
    app = Flask(__name__)
    rpc_api = JSONRPCAPI()
    register_methods(rpc_api.dispatcher, clients, payments)

    @app.route('/api/<api_method_name>')
    def api_proxy(api_method_name):
        public_api = qsc_pb2.DESCRIPTOR.services_by_name['PublicAPI']
        api_method = public_api.FindMethodByName(api_method_name)
        if api_method is None:
            return Response(response='Unknown API method', status=404)
        api_request = getattr(qsc_pb2, api_method.input_type.name)()

        for arg in request.args:
            field = api_method.input_type.fields_by_name.get(arg)
            if field is None:
                return Response(response='Invalid args %s' % arg, status=400)
            try:
                _set_query_arg(api_request, field, request.args.get(arg))
            except (TypeError, ValueError) as exc:
                return Response(response='Invalid value for %s: %s' % (arg, exc),
                                status=400)

        response = getattr(clients.public_stub, api_method_name)(api_request, timeout=10)
        return Response(response=MessageToJson(response, sort_keys=True),
                        status=200, mimetype='application/json')

    app.add_url_rule('/json_rpc', 'api', rpc_api.as_view(), methods=['POST'])
    return app
