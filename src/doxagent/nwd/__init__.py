"""Experimental newswire discovery; outputs never enter account execution."""

SOURCES = frozenset(
    {
        "businesswire_massive",
        "prnewswire_massive",
        "globenewswire_massive",
        "access_newswire_massive",
        "tmx_newsfile_massive",
        "synoptic_prnewswire",
        "ibkr_broadtape_press",
    }
)
SCOPE = "NWD"
CONSUMER = "nwd_v1"
