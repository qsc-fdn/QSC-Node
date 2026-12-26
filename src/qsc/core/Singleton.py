# coding=utf-8
# Distributed under the PolyForm Noncommercial License 1.0.0, see the
# accompanying file LICENSE.txt.


class Singleton(type):
    instance = None

    def __call__(cls, *args, **kw):
        instance = cls.__dict__.get('instance')
        if instance is None:
            instance = super(Singleton, cls).__call__(*args, **kw)
            cls.instance = instance
        return instance

    def reset(cls):
        if 'instance' in cls.__dict__:
            delattr(cls, 'instance')