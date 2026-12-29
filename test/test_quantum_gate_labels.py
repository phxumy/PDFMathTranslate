import pytest

from pdf2zh.translation_policy import is_quantum_gate_label


@pytest.mark.parametrize(
    "text",
    [
        "iSWAP",
        "SWAP",
        "CNOT",
        "CZ",
        "CCX",
        "QFT",
        "ECP†",
        "√iSWAP",
        "√SWAP",
        "SWAP1/4",
        "SWAP^1/4",
        "SWAP^(1/4)",
        "SWAP^{1/4}",
        " fSim ",
        "CPHASE ({v6})",
        "CPhase(π/2)",
        "Rz(−π/4)",
        "fSim({v12}, {v13})",
    ],
)
def test_standalone_standard_gate_identifiers_are_preserved(text):
    assert is_quantum_gate_label(text)


@pytest.mark.parametrize(
    "text",
    [
        "iSWAP gate",
        "The CNOT gate",
        "CNOT and iSWAP",
        "swap",
        "CV analysis",
        "SWAP gates are efficient",
        "QFT results",
        "SWAP^0/4",
        "SWAP1/0",
        "SWAP^(1/4",
        "SWAP^1/4)",
        "swap text",
        "SWAP{x}",
        "",
        "CV.",
        "CPHASE (adiabatic)",
        "CPhase (π/0)",
        "CPHASE ({v6}) is calibrated",
        "The CPHASE ({v1})",
    ],
)
def test_prose_and_unknown_math_suffixes_still_need_translation(text):
    assert not is_quantum_gate_label(text)
