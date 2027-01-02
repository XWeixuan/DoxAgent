"""Reuse the existing Scheduler configuration release for the ten approved tickers."""
import fast_lane_biopharma_fifth_release_20261221 as release

if __name__=='__main__':
    release.TICKERS=tuple('TNGX TVRD JSPR PHAR PRQR PEPG DRTS ORKA ALT AUTL'.split())
    release.RECEIPT_PREFIX='fast-lane-biopharma-sixth-'
    release.main()
