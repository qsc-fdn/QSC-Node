# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from twisted.web.resource import Resource


class MetricsResource(Resource):
    isLeaf = True

    def __init__(self, qrlnode):
        super(MetricsResource, self).__init__()
        self._qrlnode = qrlnode

    def render_GET(self, request):
        request.setHeader(b'Content-Type', b'text/plain; version=0.0.4; charset=utf-8')
        return (self._qrlnode.get_metrics() + '\n').encode('utf-8')
