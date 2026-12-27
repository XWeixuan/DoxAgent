"""Source policy shared by live publication and frozen Runtime admission."""

FAST_DISTRIBUTION = frozenset(
    {
        "access_newswire_massive",
        "businesswire_massive",
        "globenewswire_massive",
        "prnewswire_massive",
        "tmx_newsfile_massive",
        "synoptic_prnewswire",
        "ibkr_broadtape_press",
    }
)
FAST_MATCH_REQUIRED = FAST_DISTRIBUTION | {"ibkr_news"}
