"""Makes the WebAPIPythonSamples packages (WebAPI, common, google) importable from advanced_examples.

Import it before anything from those packages. advanced_examples is meant to sit in the root of a WebAPIPythonSamples
checkout (copy or unzip it there); the samples use that checkout's generated protocol code, which must be WebAPI
protocol 2.303 or later.
"""
import os
import sys

MIN_PROTOCOL_VERSION_MINOR = 303

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(1, ROOT)  # after the script's own folder, so advanced_examples modules come first

try:
    from WebAPI import webapi_2_pb2
except ImportError as e:
    raise ImportError(f"advanced_examples must be in the root of a WebAPIPythonSamples checkout; can't import the "
                      f"WebAPI package from {ROOT}: {e}") from None

if webapi_2_pb2.PROTOCOL_VERSION_MINOR < MIN_PROTOCOL_VERSION_MINOR:
    raise ImportError(f"advanced_examples needs WebAPI protocol 2.{MIN_PROTOCOL_VERSION_MINOR} or later, but the "
                      f"protocol code in {ROOT} is 2.{webapi_2_pb2.PROTOCOL_VERSION_MINOR}. Update the checkout, or "
                      "download the protocol from https://partners.cqg.com/api-resources/web-api/documentation and "
                      "regenerate it with proto/generater.cmd (see proto/ReadMe.txt).")
