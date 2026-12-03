"""Tests for stackup parsing (.kicad_pcb s-expression) and XLSX report."""

import pytest
from openpyxl import load_workbook

pd = pytest.importorskip("pandas")

BOARD_WITH_STACKUP = """\
(kicad_pcb
  (version 20221018)
  (property "VERSION" "Rev A")
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (material "FR4")
             (thickness 1.51) (color "#4D4D4D")
             (epsilon_r 4.5) (loss_tangent 0.02))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
    (pad_to_mask_clearance 0)
  )
)
"""


def test_get_stackup_info_parses_layers(make_process_manager, tmp_path):
    board_file = tmp_path / "project.kicad_pcb"
    board_file.write_text(BOARD_WITH_STACKUP)

    pm = make_process_manager()
    layers = pm.get_stackup_info(str(board_file))

    assert len(layers) == 3
    assert layers[0] == {
        "Layer": 1,
        "Name": "F.Cu",
        "Type": "copper",
        "Material": None,
        "Thickness": 0.035,
        "Color": None,
        "Dielectric Constant": None,
        "Loss Tangent": None,
    }
    assert layers[1]["Name"] == "dielectric 1"
    assert layers[1]["Type"] == "core"
    assert layers[1]["Material"] == "FR4"
    assert layers[1]["Color"] == "#4D4D4D"
    assert layers[1]["Thickness"] == 1.51
    assert layers[1]["Dielectric Constant"] == 4.5
    assert layers[1]["Loss Tangent"] == 0.02
    assert layers[2]["Layer"] == 3


def test_get_stackup_info_supports_legacy_name_property(
    make_process_manager, tmp_path
):
    board_file = tmp_path / "legacy.kicad_pcb"
    board_file.write_text(
        BOARD_WITH_STACKUP.replace('(layer "F.Cu"', '(layer (name "F.Cu")')
    )

    layers = make_process_manager().get_stackup_info(str(board_file))

    assert layers[0]["Name"] == "F.Cu"
    assert layers[0]["Type"] == "copper"


def test_stackup_xlsx_report(make_process_manager, tmp_path):
    board_file = tmp_path / "project.kicad_pcb"
    board_file.write_text(BOARD_WITH_STACKUP)
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    pm = make_process_manager()
    pm.genarate_stackup_info(str(out_dir), str(board_file), "proj")

    xlsx = out_dir / "proj.xlsx"
    assert xlsx.exists()
    df = pd.read_excel(xlsx, sheet_name="Stackup", header=6, nrows=3)
    assert list(df.columns) == [
        "Layer",
        "Name",
        "Stack up",
        "Type",
        "Description",
        "Base Thickness (mm)",
        "Dielectric Constant (εr)",
        "Loss Tangent",
    ]
    assert list(df["Name"]) == ["F.Cu", "dielectric 1", "B.Cu"]
    assert df.loc[0, "Description"] == "Copper"
    assert df.loc[1, "Dielectric Constant (εr)"] == 4.5

    workbook = load_workbook(xlsx, data_only=False)
    sheet = workbook["Stackup"]
    assert sheet["A1"].value == "BOARD STACKUP REPORT"
    assert sheet["A1"].font.name == "Arial"
    assert sheet["B4"].value == "proj"
    assert sheet["F4"].value == "Rev A"
    assert sheet["A8"].value == 1
    assert sheet["A9"].value is None
    assert sheet["A10"].value == 2
    assert sheet["D8"].value == "Foil"
    assert sheet["D9"].value == "Core"
    assert sheet["F11"].value == "=SUM(F8:F10)"
    assert sheet["C8"].fill.fgColor.rgb == "FFD6B656"
    assert sheet["C9"].fill.fgColor.rgb == "FFA9D18E"
    assert sheet.freeze_panes == "A8"
    assert sheet.sheet_view.showGridLines is False
    assert sheet.page_setup.orientation == "landscape"
    workbook.close()

    values_workbook = load_workbook(xlsx, data_only=True)
    assert values_workbook["Stackup"]["F11"].value == pytest.approx(1.58)
    values_workbook.close()


def test_missing_stackup_raises(make_process_manager, tmp_path):
    board_file = tmp_path / "project.kicad_pcb"
    board_file.write_text("(kicad_pcb (version 20221018))\n")

    pm = make_process_manager()
    with pytest.raises(RuntimeError, match="stack"):
        pm.genarate_stackup_info(str(tmp_path), str(board_file), "proj")
