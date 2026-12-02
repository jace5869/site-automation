"""Extract certificate request PEM blocks without copying adjacent private keys."""
import re

_CSR_PEM = re.compile(
    r"^-----BEGIN ((?:NEW )?CERTIFICATE REQUEST)-----[ \t]*\r?\n"
    r"(?:[ \t]*(?:[A-Za-z0-9+/=]+)?[ \t]*\r?\n)+-----END \1-----[ \t]*(?:\r?\n|$)",   # blank lines inside are allowed (OpenSSL reads them)
    re.MULTILINE,
)
_PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")


def split_csr_pem(data):
    blocks = [block.group() for block in _CSR_PEM.finditer(data)]
    return "".join(block if block.endswith("\n") else block + "\n" for block in blocks), bool(_PRIVATE_KEY.search(data))
