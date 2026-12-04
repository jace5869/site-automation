"""1.157.0: the one LUN identity rule, shared by ops_model, ops_match and the NetApp DB reader. Standard library only, no imports
from the portal: every reader can import it alone."""


def lun_rel(path, volume=""):
    """A LUN's identity inside its volume - the ONTAP path without /vol/<volume>/ (qtree/lun), so two LUNs of one basename
    in two qtrees stay two. The same key for the live inventory, the report-DB fallback and the datastore match."""
    p = str(path or "").strip().strip("/")
    vol = str(volume or "").strip("/")
    if vol and p.startswith("vol/" + vol + "/"):
        p = p[len("vol/" + vol + "/"):]
    return p
