from setuptools import setup, Extension
from Cython.Build import cythonize
import os
import platform
import subprocess
import sys

# Locate OpenSSL headers/libraries (hash.c includes <openssl/sha.h>)
if sys.platform == 'darwin':
    try:
        openssl_prefix = subprocess.check_output(
            ['brew', '--prefix', 'openssl']).decode().strip()
    except Exception:
        openssl_prefix = '/opt/homebrew/opt/openssl'
    openssl_include = os.path.join(openssl_prefix, 'include')
    openssl_lib = os.path.join(openssl_prefix, 'lib')
elif sys.platform == 'win32':
    openssl_prefix = os.environ.get('OPENSSL_DIR', r'C:\\Program Files\\OpenSSL-Win64')
    openssl_include = os.path.join(openssl_prefix, 'include')
    openssl_lib = os.path.join(openssl_prefix, 'lib')
else:
    openssl_include = '/usr/include/openssl'
    openssl_lib = os.path.join('/usr/lib', platform.machine() + '-linux-gnu')

# List of C source files
c_sources = [
    os.path.join('xmss-reference', 'xmss_core.c'),
    os.path.join('xmss-reference', 'hash.c'),
    os.path.join('xmss-reference', 'utils.c'),  # Add this line
    os.path.join('xmss-reference', 'xmss_commons.c'),
    os.path.join('xmss-reference', 'wots.c'),
    os.path.join('xmss-reference', 'randombytes.c'),
    os.path.join('xmss-reference', 'fips202.c'),
    os.path.join('xmss-reference', 'hash_address.c'),
    os.path.join('xmss-reference', 'params.c'),
    #os.path.join('xmss-reference', 'xmss_core_fast.c'),

    # Add other C source files as needed
]

# Include directories
include_dirs = [
    'xmss-reference',
    openssl_include,
    # Add other include directories if needed
]

# Library directories
library_dirs = [
    openssl_lib,
]

# Libraries to link against
libraries = [
    'ssl',
    'crypto',
]
# Define the extension module
extensions = [
    Extension(
        name='xmssmt_wrapper',
        sources=['xmssmt_wrapper.pyx'] + c_sources,
        include_dirs=include_dirs,
        library_dirs=library_dirs,
        libraries=libraries,
        language='c',
    )
]

# Setup script
setup(
    name='xmssmt_wrapper',
    ext_modules=cythonize(extensions),
)