# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from flask import Flask, Response, request
from google.protobuf.json_format import MessageToJson
from jsonrpc.backend.flask import JSONRPCAPI

from qsc.generated import qsc_pb2
from qsc.proxy.jsonrpc import register_methods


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
            if arg not in api_method.input_type.fields_by_name:
                raise Exception('Invalid args %s' % arg)
            data_type = type(getattr(api_request, arg))
            if data_type == bool and request.args[arg].lower() == 'false':
                continue
            setattr(api_request, arg, data_type(request.args.get(arg, type=data_type)))

        response = getattr(clients.public_stub, api_method_name)(api_request, timeout=10)
        return Response(response=MessageToJson(response, sort_keys=True),
                        status=200, mimetype='application/json')

    app.add_url_rule('/json_rpc', 'api', rpc_api.as_view(), methods=['POST'])
    return app
