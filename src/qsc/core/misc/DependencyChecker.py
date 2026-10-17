#!/usr/bin/env python
# -*- coding:utf-8 -*-

import sys
import os
import re

from importlib.metadata import version, PackageNotFoundError
from packaging.version import parse as parse_version


class DependencyChecker:
    @staticmethod
    def _get_requirements_path():
        return os.path.abspath(os.path.join(os.path.dirname(__file__),
                                            os.path.pardir,
                                            os.path.pardir,
                                            os.path.pardir,
                                            os.path.pardir,
                                            "requirements.txt"))

    @staticmethod
    def _check_requirement(req_str):
        match = re.match(r'([a-zA-Z0-9_.\-]+)\s*([<>=!~]+)\s*([^,\s;]+)', req_str)
        if not match:
            # No version specifier: the requirement is simply that the package is installed.
            pkg_name = req_str.strip()
            if not pkg_name:
                return True
            pkg_name = pkg_name.replace('-', '_')
            try:
                version(pkg_name)
                return True
            except PackageNotFoundError:
                return False
        pkg_name, op, req_version = match.groups()
        pkg_name = pkg_name.replace('-', '_')
        try:
            installed = version(pkg_name)
        except PackageNotFoundError:
            return False
        installed_v = parse_version(installed)
        req_v = parse_version(req_version)
        if op == '==':
            return installed_v == req_v
        if op == '!=':
            return installed_v != req_v
        if op == '>=':
            return installed_v >= req_v
        if op == '<=':
            return installed_v <= req_v
        if op == '>':
            return installed_v > req_v
        if op == '<':
            return installed_v < req_v
        if op == '~=':
            return installed_v >= req_v and installed_v < parse_version(
                '.'.join(str(x) for x in req_v.release[:-1]) + '.' + str(req_v.release[-1] + 1)
            )
        return True

    @staticmethod
    def check():
        requirements_path = DependencyChecker._get_requirements_path()

        requirements = []
        with open(requirements_path, "r") as fp:
            for line in fp.readlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                # Remove environment markers like "; python_version<\"3.8\""
                req_str = line.split(";")[0].strip()
                if req_str:
                    requirements.append(req_str)

        missing = []
        for req in requirements:
            if not DependencyChecker._check_requirement(req):
                missing.append(req)

        if missing:
            sys.exit("dependencies not satisfied, run [pip3 install -r requirements.txt] first. \n {}".format(
                ", ".join(missing)
            ))
