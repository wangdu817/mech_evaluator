"""Windows v252 native gas interpreter log formats."""
import re
from types import SimpleNamespace

import pytest
from pyteck.respecth.backends.chemkin_cli import process, protocol

from pyteck.respecth.backends.chemkin_cli.process import ProtocolError
from pyteck.respecth.backends.chemkin_cli.protocol import _checked_chemistry


V252_GAS_REPORT = """\
 SPECIES                 S  G  MOLECULAR  TEMPERATURE  ELEMENT COUNT
 CONSIDERED              E  E  WEIGHT     LOW    HIGH          O         H
 -----------------------------------------------------------------------
     1. H2               G  0 2.0159E+00   200   3500          0         2
     2. O2               G  0 3.1999E+01   200   3500          2         0
 -----------------------------------------------------------------------

                                                      (k = A T**b exp(-E/RT))
      REACTIONS CONSIDERED                              A        b        E

   1. 2H2+O2<=>2H2O                               1.20E+17   -1.0        0.0
      Declared duplicate reaction...
   2. 2H2+O2<=>2H2O                               2.00E+17   -1.0        0.0

 UNITS for the preceding reactions (unless otherwise noted):
 NO ERRORS FOUND ON INPUT:
 ASCII Vers. 4.5.0 Chemkin linkfile chem.asc written.
"""


@pytest.mark.parametrize(
    "text, species, reaction_count, valid",
    [(V252_GAS_REPORT, ["H2", "O2"], 2, True),
     (V252_GAS_REPORT, ["H2", "OH"], 2, False),
     (V252_GAS_REPORT, ["H2", "O2"], 3, False),
     (V252_GAS_REPORT.replace("2. O2", "3. O2"), ["H2", "O2"], 2, False),
     (V252_GAS_REPORT.replace("2. 2H2", "1. 2H2"), ["H2", "O2"], 2, False)],
    ids=["valid", "wrong-species", "wrong-count", "species-index-gap", "reaction-index-repeat"],
)
def test_v252_native_numbered_tables(tmp_path, text, species, reaction_count, valid):
    log = tmp_path / "chem.out"
    log.write_text(text, encoding="utf-8")
    case = SimpleNamespace(mechanism=SimpleNamespace(species=species))
    if valid:
        _checked_chemistry(log, case, reaction_count)
    else:
        with pytest.raises(ProtocolError, match="preprocess_failed"):
            _checked_chemistry(log, case, reaction_count)


@pytest.mark.parametrize("defect", [
    "bad_arrow", "late_truncation", "duplicate_report", "conflicting_summary", "duplicate_expected",
    "legacy_duplicate", "native_missing_footer", "species_short_row", "reaction_no_coeff",
    "reaction_nonfinite", "native_missing_header", "same_name_new_number",
    "wrong_case", "missing_species_row", "missing_reaction_row", "reaction_empty_rhs",
])
def test_r2_rejects_bad_report(tmp_path, defect):
    report = V252_GAS_REPORT
    names = ["H2", "O2"]
    if defect == "bad_arrow":
        report = re.sub(r"(?m)^   2\..*$", "   2. garbage >", report)
    elif defect == "late_truncation":
        report = report.replace(" UNITS for", "  3. truncated\n UNITS for")
    elif defect == "duplicate_report":
        report *= 2
    elif defect == "conflicting_summary":
        report += "NUMBER OF REACTIONS: 42\n"
    elif defect == "duplicate_expected":
        names.append("H2")
    elif defect == "legacy_duplicate":
        report = "NUMBER OF SPECIES: 2\nNUMBER OF REACTIONS: 2\nSPECIES TABLE:\n1 H2\n1 O2\nNO ERRORS FOUND\n"
    elif defect == "native_missing_footer":
        report = report.replace("UNITS for the preceding reactions", "UNITS")
    elif defect == "native_missing_header":
        report = report.replace("REACTIONS CONSIDERED", "REACTIONS")
    elif defect == "species_short_row":
        report = re.sub(r"(?m)^     2\..*$", "     2. O2 G 0 3.1999E+01", report)
    elif defect == "reaction_no_coeff":
        report = re.sub(r"(?m)^   2\..*$", "   2. 2H2+O2<=>2H2O", report)
    elif defect == "reaction_nonfinite":
        report = report.replace("2.00E+17", "1.0E+999")
    elif defect == "reaction_empty_rhs":
        report = report.replace("2H2+O2<=>2H2O", "2H2+O2<=>")
    elif defect == "same_name_new_number":
        report = report.replace("2. O2", "2. H2")
    elif defect == "wrong_case":
        report = report.replace("2. O2", "2. o2")
    elif defect == "missing_species_row":
        report = re.sub(r"(?m)^     1\..*\n", "", report)
    elif defect == "missing_reaction_row":
        report = re.sub(r"(?m)^   1\..*\n", "", report)
    p = tmp_path / "chem.out"
    p.write_text(report, encoding="utf-8")
    with pytest.raises(process.ProtocolError, match="preprocess_failed"):
        protocol._checked_chemistry(p, SimpleNamespace(mechanism=SimpleNamespace(species=names)), 2)
