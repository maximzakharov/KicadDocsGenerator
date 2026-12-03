# For better annotation.
from __future__ import annotations

import csv
import logging
import math

# System base libraries
import os
import re
import shutil
from collections import defaultdict
from datetime import datetime

import pandas as pd

# Interaction with KiCad.
import pcbnew
import wx

# Application definitions.
from .config import netlistFileName, placementFileName, plotPlan

term_regex = r"""(?mx)
    \s*(?:
        (?P<brackl>\()|
        (?P<brackr>\))|
        (?P<num>\-?\d+\.\d+|\-?\d+)|
        (?P<sq>"[^"]*")|
        (?P<s>[^(^)\s]+)
       )"""


class ProcessManager:
    def __init__(self):
        self.board = pcbnew.GetBoard()
        self.bom = []
        self.components = []

    def is_number(self, str):
        try:
            float(str)
            return True
        except ValueError:
            return False

    def to_float(self, string):
        num = 0
        if string and self.is_number(string):
            num = float(string)
        return num

    def generate_gerber(self, temp_dir):
        """Generate the Gerber files."""
        logging.info("Starting Gerber generation...")
        settings = self.board.GetDesignSettings()
        settings.m_SolderMaskMargin = 0
        settings.m_SolderMaskMinWidth = 0

        plot_controller = pcbnew.PLOT_CONTROLLER(self.board)

        plot_options = plot_controller.GetPlotOptions()
        plot_options.SetOutputDirectory(temp_dir)
        plot_options.SetPlotFrameRef(False)
        plot_options.SetSketchPadLineWidth(pcbnew.FromMM(0.1))
        plot_options.SetAutoScale(False)
        plot_options.SetScale(1)
        plot_options.SetMirror(False)
        plot_options.SetUseGerberAttributes(True)
        plot_options.SetUseGerberProtelExtensions(False)
        plot_options.SetUseAuxOrigin(True)
        plot_options.SetSubtractMaskFromSilk(True)
        plot_options.SetDrillMarksType(0)  # NO_DRILL_SHAPE

        if hasattr(plot_options, "SetExcludeEdgeLayer"):
            plot_options.SetExcludeEdgeLayer(True)

        for layer_info in plotPlan:
            if self.board.IsLayerEnabled(layer_info[1]):
                plot_controller.SetLayer(layer_info[1])
                plot_controller.OpenPlotfile(
                    layer_info[0], pcbnew.PLOT_FORMAT_GERBER, layer_info[2]
                )
                plot_controller.PlotLayer()

        plot_controller.ClosePlot()
        logging.info("Gerber generation completed.")

    def generate_drills(self, temp_dir):
        """Generate the drill file."""
        logging.info("Starting drill file generation...")
        drill_writer = pcbnew.EXCELLON_WRITER(self.board)

        drill_writer.SetOptions(
            False, True, self.board.GetDesignSettings().GetAuxOrigin(), True
        )
        drill_writer.SetFormat(True)
        drill_writer.CreateDrillandMapFilesSet(temp_dir, True, False)
        logging.info("Drill file generation completed.")

    def generate_netlist(self, temp_dir):
        """Generate the connection netlist."""
        logging.info("Starting netlist generation...")
        netlist_writer = pcbnew.IPC356D_WRITER(self.board)
        netlist_writer.Write(os.path.join(temp_dir, netlistFileName))
        logging.info("Netlist generation completed.")

    def generate_positions(self, temp_dir):
        """Generate the position files."""
        logging.info("Starting position file generation...")
        if hasattr(self.board, "GetModules"):
            footprints = list(self.board.GetModules())
        else:
            footprints = list(self.board.GetFootprints())

        # sort footprint after designator
        footprints.sort(key=lambda x: x.GetReference())

        # unique designator dictionary
        footprint_designators = defaultdict(int)
        for i, footprint in enumerate(footprints):
            # count unique designators
            footprint_designators[footprint.GetReference()] += 1
        bom_designators = footprint_designators.copy()

        # if len(footprint_designators.items()) > 0:
        #     with open((os.path.join(temp_dir, designatorsFileName)), 'w', encoding='utf-8') as f:
        #         for key, value in footprint_designators.items():
        #             f.write('%s:%s\n' % (key, value))

        for i, footprint in enumerate(footprints):
            try:
                footprint_name = str(footprint.GetFPID().GetFootprintName())
            except AttributeError:
                footprint_name = str(footprint.GetFPID().GetLibItemName())

            layer = {
                pcbnew.F_Cu: "top",
                pcbnew.B_Cu: "bottom",
            }.get(footprint.GetLayer())

            # mount_type = {
            #     0: 'smt',
            #     1: 'tht',
            #     2: 'smt'
            # }.get(footprint.GetAttributes())

            if not footprint.GetAttributes() & pcbnew.FP_EXCLUDE_FROM_POS_FILES:
                # append unique ID if duplicate footprint designator
                unique_id = ""
                if footprint_designators[footprint.GetReference()] > 1:
                    unique_id = str(footprint_designators[footprint.GetReference()])
                    footprint_designators[footprint.GetReference()] -= 1

                designator = "{}{}{}".format(
                    footprint.GetReference(), "" if unique_id == "" else "_", unique_id
                )
                mid_x = (
                    footprint.GetPosition()[0]
                    - self.board.GetDesignSettings().GetAuxOrigin()[0]
                ) / 1000000.0
                mid_y = (
                    (
                        footprint.GetPosition()[1]
                        - self.board.GetDesignSettings().GetAuxOrigin()[1]
                    )
                    * -1.0
                    / 1000000.0
                )
                rotation = (
                    footprint.GetOrientation().AsDegrees()
                    if hasattr(footprint.GetOrientation(), "AsDegrees")
                    else footprint.GetOrientation() / 10.0
                )
                # Get the rotation offset to be added to the actual rotation prioritizing the explicated by the
                # designer at the standards symbol fields. If not specified use the internal database.
                rotation_offset = self._get_rotation_offset_from_footprint(
                    footprint
                )  # or self._get_rotation_from_db(footprint)
                rotation = (rotation + rotation_offset) % 360.0

                # position offset needs to take rotation into account
                pos_offset = self._get_position_offset_from_footprint(footprint)
                rsin = math.sin(rotation / 180 * math.pi)
                rcos = math.cos(rotation / 180 * math.pi)
                pos_offset = (
                    pos_offset[0] * rcos - pos_offset[1] * rsin,
                    pos_offset[0] * rsin + pos_offset[1] * rcos,
                )
                mid_x, mid_y = tuple(map(sum, zip((mid_x, mid_y), pos_offset)))

                self.components.append(
                    {
                        "Designator": designator,
                        "Mid X": mid_x,
                        "Mid Y": mid_y,
                        "Rotation": rotation,
                        "Layer": layer,
                    }
                )

            excluded_from_bom = (
                footprint.GetAttributes() & pcbnew.FP_EXCLUDE_FROM_BOM
            )
            if not excluded_from_bom and not self._is_dnp(footprint):
                # append unique ID if we are dealing with duplicate bom designator
                unique_id = ""
                if bom_designators[footprint.GetReference()] > 1:
                    unique_id = str(bom_designators[footprint.GetReference()])
                    bom_designators[footprint.GetReference()] -= 1

                mfr_pn = self._get_mfr_pn_from_footprint(footprint)
                normalized_footprint = self._normalize_footprint_name(footprint_name)

                # merge identical parts into a single BOM line: a given
                # manufacturer part number identifies the part for purchasing
                # (the same part may sit on differently named footprints,
                # e.g. CM4_Connector_1/_2); parts without a part number fall
                # back to footprint + value so they do not all collapse
                # into one meaningless line
                insert = True
                for component in self.bom:
                    if mfr_pn:
                        same_part = component["Mfr_Part_Number"] == mfr_pn
                    else:
                        same_part = (
                            component["Mfr_Part_Number"] == ""
                            and component["Footprint"] == normalized_footprint
                            and component["Value"] == footprint.GetValue()
                        )
                    if same_part:
                        component["Designator"] += ", " + "{}{}{}".format(
                            footprint.GetReference(),
                            "" if unique_id == "" else "_",
                            unique_id,
                        )
                        component["Quantity"] += 1
                        component["Total price"] += self.to_float(
                            component["Unit price"]
                        )
                        insert = False

                # add component to BOM
                try:
                    if insert:
                        self.bom.append(
                            {
                                "Designator": "{}{}{}".format(
                                    footprint.GetReference(),
                                    "" if unique_id == "" else "_",
                                    unique_id,
                                ),
                                "Footprint": normalized_footprint,
                                "Value": footprint.GetValue(),
                                # 'Mount': mount_type,
                                "Mfr_Part_Number": mfr_pn,
                                "Mfr_Name": self._get_mfr_name_from_footprint(
                                    footprint
                                ),
                                "Quantity": 1,
                                "LCSC_Part": self._get_lcsc_pn_from_footprint(
                                    footprint
                                ),
                                "Link": self._get_link_from_footprint(footprint),
                                "Unit price": self._get_unit_price_from_footprint(
                                    footprint
                                ),
                                "Total price": self.to_float(
                                    self._get_unit_price_from_footprint(footprint)
                                ),
                            }
                        )
                except Exception as e:
                    logging.error(f"footprint - {footprint.GetReference()} {str(e)}")
                    wx.MessageBox(
                        f"footprint - {footprint.GetReference()} {str(e)}",
                        "Error",
                        wx.OK | wx.ICON_ERROR,
                    )

        if len(self.components) > 0:
            with open(
                (os.path.join(temp_dir, placementFileName)),
                "w",
                newline="",
                encoding="utf-8",
            ) as outfile:
                csv_writer = csv.writer(outfile)
                # writing headers of CSV file
                csv_writer.writerow(self.components[0].keys())

                for component in self.components:
                    # writing data of CSV file
                    if "**" not in component["Designator"]:
                        # Check if component's designator exists in any of the BOM designator strings
                        found = False
                        for bom_item in self.bom:
                            if component["Designator"] in bom_item["Designator"].split(
                                ", "
                            ):
                                found = True
                                break

                        if found:
                            csv_writer.writerow(component.values())
            logging.info("Position file generation completed.")

    def generate_bom(self, temp_dir, project_name):
        logging.info("Starting BOM generation...")
        name = os.path.join(temp_dir, "Bill of Materials-" + project_name)
        bom_path = name + ".csv"

        if len(self.bom) > 0:
            with open(bom_path, "w", newline="", encoding="utf-8") as outfile:
                csv_writer = csv.writer(outfile)
                # writing headers of CSV file
                csv_writer.writerow(self.bom[0].keys())

                # Output all of the component information
                for component in self.bom:
                    # writing data of CSV file
                    if "**" not in component["Designator"]:
                        csv_writer.writerow(component.values())

            writer = pd.ExcelWriter(name + ".xlsx")
            read_file = pd.read_csv(bom_path)
            read_file.to_excel(writer, sheet_name="BOM", index=False, na_rep="NaN")
            sheet = writer.sheets["BOM"]
            for column in read_file:
                # astype first, then fillna: pandas >= 3 keeps NaN through
                # astype(str) and fillna("") on float columns warns
                widths = read_file[column].astype(str).fillna("").str.len().max()
                column_width = max(0 if pd.isna(widths) else int(widths), len(column))
                col_idx = read_file.columns.get_loc(column)
                sheet.set_column(col_idx, col_idx, column_width)

            writer.close()
        logging.info("BOM generation completed.")

    def parse_sexp(self, sexp):
        # index = sexp.find("stackup", 0)
        # index_end = sexp.find("copper_finish", index)
        # print(str(index))
        # return " "
        stack = []
        out = []
        dbg = False

        if dbg:
            print("%-6s %-14s %-44s %-s" % tuple("term value out stack".split()))
        for termtypes in re.finditer(term_regex, sexp):
            # wx.MessageBox(str(termtypes), "OK", wx.OK)
            term, value = [(t, v) for t, v in termtypes.groupdict().items() if v][0]
            if dbg:
                print("%-7s %-14s %-44r %-r" % (term, value, out, stack))
            if term == "brackl":
                stack.append(out)
                out = []
            elif term == "brackr":
                assert stack, "Trouble with nesting of brackets"
                tmpout, out = out, stack.pop(-1)
                out.append(tmpout)
            elif term == "num":
                v = float(value)
                if v.is_integer():
                    v = int(v)
                out.append(v)
            elif term == "sq":
                out.append(value[1:-1])
            elif term == "s":
                out.append(value)
            else:
                raise NotImplementedError("Error: %r" % (term, value))
        assert not stack, "Trouble with nesting of brackets"
        return out[0]

    def get_stackup_info(self, board_file):
        keys = [
            "Layer",
            "Name",
            "Type",
            "Material",
            "Thickness",
            "Color",
            "Dielectric Constant",
            "Loss Tangent",
        ]
        layers = []
        with open(board_file, "rb") as f:
            data = f.read()

        sexp = self.parse_sexp(data.decode("utf-8"))
        setup = next(
            (
                entry
                for entry in sexp
                if isinstance(entry, list) and entry and entry[0] == "setup"
            ),
            [],
        )
        stackup = next(
            (
                entry
                for entry in setup[1:]
                if isinstance(entry, list) and entry and entry[0] == "stackup"
            ),
            [],
        )

        for layer in stackup[1:]:
            if not isinstance(layer, list) or not layer or layer[0] != "layer":
                continue

            layer_dict = dict.fromkeys(keys)
            layer_dict["Layer"] = len(layers) + 1
            if len(layer) > 1 and isinstance(layer[1], str):
                layer_dict["Name"] = layer[1]

            for properties in layer[1:]:
                if not isinstance(properties, list) or len(properties) < 2:
                    continue
                key, value = properties[:2]
                if key == "name":
                    layer_dict["Name"] = value
                elif key == "type":
                    layer_dict["Type"] = value
                elif key == "color":
                    layer_dict["Color"] = value
                elif key == "thickness":
                    layer_dict["Thickness"] = value
                elif key == "material":
                    layer_dict["Material"] = value
                elif key == "epsilon_r":
                    layer_dict["Dielectric Constant"] = value
                elif key == "loss_tangent":
                    layer_dict["Loss Tangent"] = value
            layers.append(layer_dict)

        return layers

    def get_revision(self, board_file):
        logging.debug("Getting revision from board file: " + board_file)
        try:
            with open(board_file, "r") as file:
                for line in file:
                    match = re.search(r'property "VERSION" "([^"]+)"', line)
                    if match:
                        version = match.group(1)
                        return version
        except Exception as e:
            logging.error(str(e))
        return None

    def genarate_stackup_info(self, temp_dir, board_file, project_name):
        logging.info("Generating stackup info...")
        name = os.path.join(temp_dir, project_name)
        stack = self.get_stackup_info(board_file)
        if not stack:
            raise RuntimeError("Configure the PCB stack.")

        headers = [
            "Layer",
            "Name",
            "Stack up",
            "Type",
            "Description",
            "Base Thickness (mm)",
            "Dielectric Constant (εr)",
            "Loss Tangent",
        ]
        header_row = 6
        data_start_row = header_row + 1
        total_row = data_start_row + len(stack)
        source_file = os.path.basename(board_file)
        revision = self.get_revision(board_file) or "—"

        with pd.ExcelWriter(name + ".xlsx", engine="xlsxwriter") as writer:
            workbook = writer.book
            workbook.set_calc_mode("auto")
            workbook.set_properties(
                {
                    "title": f"Board Stackup Report - {project_name}",
                    "subject": "PCB layer stack and material specification",
                    "author": "KicadDocsGenerator",
                    "comments": f"Generated from {source_file}",
                }
            )
            sheet = workbook.add_worksheet("Stackup")
            writer.sheets["Stackup"] = sheet
            sheet.hide_gridlines(2)
            sheet.set_zoom(90)
            sheet.set_column("A:A", 8)
            sheet.set_column("B:B", 18)
            sheet.set_column("C:C", 38)
            sheet.set_column("D:D", 22)
            sheet.set_column("E:E", 20)
            sheet.set_column("F:F", 20)
            sheet.set_column("G:G", 24)
            sheet.set_column("H:H", 18)

            title_format = workbook.add_format(
                {
                    "font_name": "Arial",
                    "font_size": 20,
                    "bold": True,
                    "font_color": "#FFFFFF",
                    "bg_color": "#17365D",
                    "align": "left",
                    "valign": "vcenter",
                }
            )
            subtitle_format = workbook.add_format(
                {
                    "font_name": "Arial",
                    "font_size": 10,
                    "font_color": "#D9EAF7",
                    "bg_color": "#17365D",
                    "align": "left",
                    "valign": "vcenter",
                }
            )
            label_format = workbook.add_format(
                {
                    "font_name": "Arial",
                    "font_size": 10,
                    "bold": True,
                    "font_color": "#17365D",
                    "valign": "vcenter",
                }
            )
            value_format = workbook.add_format(
                {
                    "font_name": "Arial",
                    "font_size": 10,
                    "font_color": "#404040",
                    "bottom": 1,
                    "bottom_color": "#D9E2F3",
                    "valign": "vcenter",
                }
            )
            header_format = workbook.add_format(
                {
                    "font_name": "Arial",
                    "font_size": 10,
                    "bold": True,
                    "font_color": "#FFFFFF",
                    "bg_color": "#2F75B5",
                    "border": 1,
                    "border_color": "#D9E2F3",
                    "align": "center",
                    "valign": "vcenter",
                    "text_wrap": True,
                }
            )
            total_format = workbook.add_format(
                {
                    "font_name": "Arial",
                    "font_size": 11,
                    "bold": True,
                    "font_color": "#FFFFFF",
                    "bg_color": "#17365D",
                    "border": 1,
                    "border_color": "#17365D",
                    "align": "right",
                    "valign": "vcenter",
                }
            )
            total_number_format = workbook.add_format(
                {
                    "font_name": "Arial",
                    "font_size": 11,
                    "bold": True,
                    "font_color": "#FFFFFF",
                    "bg_color": "#17365D",
                    "border": 1,
                    "border_color": "#17365D",
                    "align": "center",
                    "valign": "vcenter",
                    "num_format": '0.000 "mm"',
                }
            )
            note_format = workbook.add_format(
                {
                    "font_name": "Arial",
                    "font_size": 9,
                    "italic": True,
                    "font_color": "#666666",
                    "text_wrap": True,
                    "valign": "top",
                }
            )

            sheet.merge_range("A1:H1", "BOARD STACKUP REPORT", title_format)
            sheet.merge_range(
                "A2:H2", "Layer stack and material specification", subtitle_format
            )
            sheet.set_row(0, 32)
            sheet.set_row(1, 20)
            sheet.write("A4", "Project", label_format)
            sheet.merge_range("B4:D4", project_name, value_format)
            sheet.write("E4", "Revision", label_format)
            sheet.merge_range("F4:H4", revision, value_format)
            sheet.write("A5", "Source", label_format)
            sheet.merge_range("B5:D5", source_file, value_format)
            sheet.write("E5", "Generated", label_format)
            sheet.merge_range(
                "F5:H5", datetime.now().strftime("%Y-%m-%d %H:%M"), value_format
            )
            sheet.set_row(3, 22)
            sheet.set_row(4, 22)

            for column, header in enumerate(headers):
                sheet.write(header_row, column, header, header_format)
            sheet.set_row(header_row, 34)

            row_colors = {
                "copper": "#FCE4D6",
                "core": "#E2F0D9",
                "prepreg": "#FFF2CC",
                "mask": "#E4DFEC",
                "silk": "#DDEBF7",
                "paste": "#E7E6E6",
                "other": "#FFFFFF",
            }
            graphic_colors = {
                "copper": "#D6B656",
                "core": "#A9D18E",
                "prepreg": "#FFE699",
                "mask": "#00B050",
                "silk": "#FFFFFF",
                "paste": "#D9D9D9",
                "other": "#F2F2F2",
            }
            row_heights = {
                "copper": 18,
                "core": 26,
                "prepreg": 24,
                "mask": 16,
                "silk": 16,
                "paste": 16,
                "other": 23,
            }
            row_formats = {}
            for category, color in row_colors.items():
                common = {
                    "font_name": "Arial",
                    "font_size": 10,
                    "font_color": "#262626",
                    "bg_color": color,
                    "border": 1,
                    "border_color": "#B4C6E7",
                    "valign": "vcenter",
                }
                graphic_format = {
                    "bg_color": graphic_colors[category],
                    "left": 2,
                    "right": 2,
                    "top": 2 if category == "copper" else 1,
                    "bottom": 2 if category == "copper" else 1,
                    "border_color": "#7F6000",
                }
                row_formats[category] = {
                    "text": workbook.add_format(common),
                    "center": workbook.add_format({**common, "align": "center"}),
                    "number": workbook.add_format(
                        {**common, "align": "center", "num_format": "0.000###"}
                    ),
                    "stackup": workbook.add_format(graphic_format),
                }

            display_types = {
                "copper": "Foil",
                "core": "Core",
                "prepreg": "PREPREG",
                "mask": "SolderMask",
            }
            copper_layer_number = 0
            for index, layer in enumerate(stack):
                row = data_start_row + index
                layer_type = (layer["Type"] or "").lower()
                if "copper" in layer_type:
                    category = "copper"
                elif "prepreg" in layer_type:
                    category = "prepreg"
                elif "core" in layer_type:
                    category = "core"
                elif "mask" in layer_type:
                    category = "mask"
                elif "silk" in layer_type:
                    category = "silk"
                elif "paste" in layer_type:
                    category = "paste"
                else:
                    category = "other"
                formats = row_formats[category]
                material = layer["Material"]
                if not material and category == "copper":
                    material = "Copper"
                if category == "copper":
                    copper_layer_number += 1
                    layer_number = copper_layer_number
                else:
                    layer_number = None
                values = [
                    layer_number,
                    layer["Name"] or "—",
                    None,
                    display_types.get(category, layer["Type"] or "—"),
                    material or "—",
                    layer["Thickness"],
                    layer["Dielectric Constant"],
                    layer["Loss Tangent"],
                ]
                for column, value in enumerate(values):
                    if column == 2:
                        cell_format = formats["stackup"]
                    elif column in (0, 1):
                        cell_format = formats["center"]
                    elif column >= 5:
                        cell_format = formats["number"]
                    else:
                        cell_format = formats["text"]
                    sheet.write(row, column, value, cell_format)
                sheet.set_row(row, row_heights[category])

            total_thickness = sum(layer["Thickness"] or 0 for layer in stack)
            first_data_excel_row = data_start_row + 1
            last_data_excel_row = data_start_row + len(stack)
            sheet.merge_range(
                total_row, 0, total_row, 4, "Total thickness", total_format
            )
            sheet.write_formula(
                total_row,
                5,
                f"=SUM(F{first_data_excel_row}:F{last_data_excel_row})",
                total_number_format,
                total_thickness,
            )
            sheet.merge_range(total_row, 6, total_row, 7, "", total_format)
            sheet.set_row(total_row, 25)

            note_row = total_row + 2
            note = (
                f"Source: {source_file}. Values are read from the KiCad board stackup; "
                "blank fields were not specified. Total thickness includes only layers "
                "with a specified thickness. The stack-up drawing is schematic and "
                "not to scale."
            )
            sheet.merge_range(note_row, 0, note_row, 6, note, note_format)
            sheet.set_row(note_row, 32)

            sheet.autofilter(header_row, 0, total_row - 1, len(headers) - 1)
            sheet.freeze_panes(data_start_row, 0)
            sheet.set_landscape()
            sheet.set_paper(9)
            sheet.fit_to_pages(1, 1)
            sheet.center_horizontally()
            sheet.set_margins(0.3, 0.3, 0.5, 0.5)
            sheet.repeat_rows(header_row)
            sheet.set_footer("&LKicadDocsGenerator&CPage &P of &N&RKiCad")
            sheet.print_area(0, 0, note_row, len(headers) - 1)

        logging.info("Stackup info generation completed.")

    def generate_archive(self, temp_dir, temp_file, project_name):
        """Generate the files."""
        logging.info("Generating archive...")
        temp_file = shutil.make_archive(project_name, "zip", temp_dir)
        temp_file = shutil.move(temp_file, temp_dir)
        logging.info("Archive generation completed.")
        return temp_file

    @staticmethod
    def _is_dnp(footprint):
        """Return whether a footprint is marked as do-not-populate."""
        dnp_flag = getattr(pcbnew, "FP_DNP", 0)
        if dnp_flag and footprint.GetAttributes() & dnp_flag:
            return True
        is_dnp = getattr(footprint, "IsDNP", None)
        return bool(is_dnp()) if callable(is_dnp) else False

    @staticmethod
    def _get_first_field_text(footprint, keys, fallback_keys=()):
        """Return the first non-empty value among the given footprint fields.

        KiCad >= 9 raises an exception for a missing field ("Field not
        found: ..."), older versions return an empty string - treat both
        as "field not present".
        """
        for key in list(keys) + list(fallback_keys):
            try:
                value = footprint.GetFieldText(key)
            except Exception:
                continue
            if value:
                return value
        return ""

    def _get_lcsc_pn_from_footprint(self, footprint):
        """Get the LCSC stock code from standard symbol fields."""
        keys = ["LCSC_Part", "JLCPCB Part"]
        fallback_keys = ["LCSC", "JLC", "MPN", "Mpn", "mpn"]
        return self._get_first_field_text(footprint, keys, fallback_keys)

    def _get_mfr_name_from_footprint(self, footprint):
        """Get the manufacturer name from standard symbol fields."""
        return self._get_first_field_text(footprint, ["Mfr_Name"])

    def _get_mfr_pn_from_footprint(self, footprint):
        """Get the manufacturer part number from standard symbol fields."""
        return self._get_first_field_text(footprint, ["Mfr_Part_Number"])

    def _get_link_from_footprint(self, footprint):
        """Get the purchase link from standard symbol fields."""
        return self._get_first_field_text(footprint, ["Link"])

    def _get_unit_price_from_footprint(self, footprint):
        """Get the unit price from standard symbol fields."""
        return self._get_first_field_text(footprint, ["Unit price"])

    def _get_rotation_offset_from_footprint(self, footprint) -> float:
        """Get the rotation from standard symbol fields."""
        keys = ["JLCPCB Rotation Offset"]
        fallback_keys = ["JlcRotOffset", "JLCRotOffset"]

        offset = self._get_first_field_text(footprint, keys, fallback_keys)

        if not offset:
            return 0
        try:
            return float(offset)
        except ValueError:
            raise RuntimeError(
                "Rotation offset of {} is not a valid number".format(
                    footprint.GetReference()
                )
            )

    def _get_position_offset_from_footprint(self, footprint):
        """Get the position offset from standard symbol fields."""
        keys = ["JLCPCB Position Offset"]
        fallback_keys = ["JlcPosOffset", "JLCPosOffset"]

        offset = self._get_first_field_text(footprint, keys, fallback_keys)

        if not offset:
            return (0, 0)
        try:
            x, y = offset.split(",")
            return (float(x), float(y))
        except ValueError:
            raise RuntimeError(
                "Position offset of {} is not a valid pair of numbers".format(
                    footprint.GetReference()
                )
            )

    def _normalize_footprint_name(self, footprint):
        # replace footprint names of resistors, capacitors, inductors, diodes, LEDs, fuses etc, with the footprint size only
        pattern = re.compile(r"^(\w*_SMD:)?\w{1,4}_(\d+)_\d+Metric.*$")
        return pattern.sub(r"\2", footprint)
