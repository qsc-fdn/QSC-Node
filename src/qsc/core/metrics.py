# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from twisted.web.resource import Resource


def render_metrics(entries):
    """Render (name, help, value, labels) entries using prometheus_client."""
    registry = CollectorRegistry()
    families = []
    for name, help_text, value, labels in entries:
        family = GaugeMetricFamily(name, help_text, labels=list(labels.keys()) or None)
        family.add_metric(list(labels.values()), value)
        families.append(family)

    class _Collector(object):
        def collect(self):
            return families

    registry.register(_Collector())
    return generate_latest(registry).decode('utf-8')


class MetricsResource(Resource):
    isLeaf = True

    def __init__(self, qrlnode):
        super(MetricsResource, self).__init__()
        self._qrlnode = qrlnode

    def render_GET(self, request):
        request.setHeader(b'Content-Type', b'text/plain; version=0.0.4; charset=utf-8')
        return (self._qrlnode.get_metrics() + '\n').encode('utf-8')
