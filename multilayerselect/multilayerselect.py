# -*- coding: utf-8 -*-
"""
/***************************************************************************
 Multilayer Select
 Multilayer selection tools

                              -------------------
        begin                : 2020-09-01
        git sha              : $Format:%H$
        copyright            : (C) 2020 Yoann Quenach de Quivillic
        email                : yoann.quenach@gmail.com
 ***************************************************************************/

/***************************************************************************
 *                                                                         *
 *   This program is free software; you can redistribute it and/or modify  *
 *   it under the terms of the GNU General Public License as published by  *
 *   the Free Software Foundation; either version 2 of the License, or     *
 *   (at your option) any later version.                                   *
 *                                                                         *
 ***************************************************************************/
"""

import configparser
import os
import re
from functools import partial

from qgis.core import (
    Qgis,
    QgsCoordinateTransform,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsProject,
    QgsProjectVersion,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsGui, QgsVectorLayerSaveAsDialog
from qgis.PyQt.QtCore import QCoreApplication, QObject, QSettings, QTranslator, QVariant
from qgis.PyQt.QtGui import QColor, QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox, QToolBar, QToolButton, QWidget

from .icon_utils import create_icon, expression_select_icon, icon_path, invert_selection_icon, select_all_icon
from .maptools import (
    MultiSelectionAreaTool,
    MultiSelectionFreehandTool,
    MultiSelectionPolygonTool,
    MultiSelectionRadiusTool,
    update_status_message,
)
from .multiselectionexpressionbuilder import MultiLayerSelectionExpressionBuilder
from .settingsdialog import SettingsDialog
from .utils import vector_layers


class MultiLayerSelect:
    """QGIS Plugin Implementation."""

    def __init__(self, iface):
        """Constructor.

        :param iface: An interface instance that will be passed to this class
            which provides the hook by which you can manipulate the QGIS
            application at run time.
        :type iface: QgsInterface
        """
        # Save reference to the QGIS interface
        self.iface = iface
        # initialize plugin directory
        self.plugin_dir = os.path.dirname(__file__)
        # initialize locale
        locale = QSettings().value("locale/userLocale")[0:2]
        locale_path = os.path.join(self.plugin_dir, "i18n", "MultiLayerSelect_{}.qm".format(locale))

        if os.path.exists(locale_path):
            self.translator = QTranslator()
            self.translator.load(locale_path)
            QCoreApplication.installTranslator(self.translator)

        # Init settings
        self.settings = QSettings()
        self.settings.beginGroup("plugins/multilayerselect")

        self.action_container = QObject()
        self.action_container.setObjectName("MultiLayerSelect")

    def tr(self, message):
        """Get the translation for a string using Qt translation API.

        We implement this ourselves since we do not inherit QObject.

        :param message: String for translation.
        :type message: str, QString

        :returns: Translated version of message.
        :rtype: QString
        """

        return QCoreApplication.translate("MultiLayerSelect", message)

    def initGui(self):
        """Create the menu entries and toolbar icons inside the QGIS GUI."""

        # Create settings dialog
        self.settings_dialog = SettingsDialog(self.settings, self.iface.mainWindow())
        self.expression_dialog = None

        try:
            QgsProject.instance().selectionColorChanged.connect(self.on_color_changed)
            QgsProject.instance().selectionColorChanged.connect(self.settings_dialog.on_project_color_changed)
        except AttributeError:  # QGIS < 3.10
            self.settings_dialog.colorChanged.connect(self.on_color_changed)
            QgsProject.instance().readProject.connect(self.settings_dialog.on_project_color_changed)

        self.settings_dialog.settingsChanged.connect(self.on_settings_changed)

        self.toolbar = QToolBar("Multilayer Select", self.iface.mainWindow())
        self.toolbar.setObjectName("MultiSelectToolbar")

        self.about_action = QAction(
            QIcon(icon_path("about.svg")),
            self.tr("About Multilayer Select"),
            parent=self.action_container,
        )
        self.about_action.triggered.connect(self.show_about)

        self.settings_action = QAction(
            QIcon(":/images/themes/default/console/iconSettingsConsole.svg"),
            self.tr("Multilayer Select Settings"),
            parent=self.action_container,
        )
        self.settings_action.setObjectName("actionMultiLayerSelectSettings")

        self.settings_action.triggered.connect(self.show_settings)

        self.plugin_menu = self.iface.pluginMenu().addMenu(QIcon(icon_path("icon.svg")), "Multilayer Select")
        self.plugin_menu.addAction(self.about_action)
        self.plugin_menu.addAction(self.settings_action)

        self.selection_tool_button = QToolButton(self.toolbar)
        self.selection_tool_button.setPopupMode(QToolButton.MenuButtonPopup)
        self.selection_tool_button.setObjectName("selectionToolButton")

        self.advanced_selection_tool_button = QToolButton(self.toolbar)
        self.advanced_selection_tool_button.setPopupMode(QToolButton.MenuButtonPopup)
        self.advanced_selection_tool_button.setObjectName("advancedSelectionToolButton")

        self.select_rect_tool = MultiSelectionAreaTool(self.iface.mapCanvas())
        self.select_polygon_tool = MultiSelectionPolygonTool(self.iface.mapCanvas())
        self.select_freehand_tool = MultiSelectionFreehandTool(self.iface.mapCanvas())
        self.select_radius_tool = MultiSelectionRadiusTool(self.iface.mapCanvas())

        self.actions_settings = [
            SelectAction(
                text=self.tr("Select Features"),
                tooltip=self.tr("<b>Select Features by area or single click</b>"),
                icon=icon_path("selectRectangle.svg"),
                objectname="actionMultiSelectByRectangle",
                tool=self.select_rect_tool,
            ),
            SelectAction(
                text=self.tr("Select Features by Polygon"),
                icon=icon_path("selectPolygon.svg"),
                objectname="actionMultiSelectByPolygon",
                tool=self.select_polygon_tool,
            ),
            SelectAction(
                text=self.tr("Select Features by Freehand"),
                icon=icon_path("selectFreehand.svg"),
                objectname="actionMultiSelectByFreehand",
                tool=self.select_freehand_tool,
            ),
            SelectAction(
                text=self.tr("Select Features by Radius"),
                icon=icon_path("selectRadius.svg"),
                objectname="actionMultiSelectByRadius",
                tool=self.select_radius_tool,
            ),
        ]

        def on_select_tool(tool, action):
            self.selection_tool_button.setDefaultAction(action)
            if self.embedded_selection_tool_button:
                self.embedded_selection_tool_button.setDefaultAction(action)
            self.iface.mapCanvas().setMapTool(tool)

        self.select_actions = []

        # Hack to make the shortcut work before QGIS 3.32
        # Pior to 3.31, if two QAction share the same text, the Shortcut is applied to both.
        # Consequently, when the shortcut is triggered, neither are called (Ambiguous trigger)
        # See https://github.com/qgis/QGIS/pull/51593
        disambiguator = ""
        if not QgsProjectVersion(Qgis.version()) >= QgsProjectVersion("3.31"):
            disambiguator = " "

        for select_action in self.actions_settings:
            action = QAction(select_action.text + disambiguator, parent=self.action_container)
            action.setToolTip(select_action.tooltip)
            action.setObjectName(select_action.objectname)
            action.setCheckable(True)
            select_action.tool.setAction(action)

            action.triggered.connect(partial(on_select_tool, select_action.tool, action))
            self.selection_tool_button.addAction(action)
            if not self.selection_tool_button.defaultAction():
                self.selection_tool_button.setDefaultAction(action)
            self.select_actions.append(action)

        self.toolbar.addWidget(self.selection_tool_button)

        self.select_all_action = QAction(self.tr("Select All Features from All Layers"), parent=self.action_container)
        self.select_all_action.setToolTip("<b>{}</b>".format(self.select_all_action.text()))
        self.select_all_action.setObjectName("actionMultiSelectAll")
        self.select_all_action.triggered.connect(self.select_all)
        self.advanced_selection_tool_button.addAction(self.select_all_action)
        self.advanced_selection_tool_button.setDefaultAction(self.select_all_action)

        self.invert_all_action = QAction(self.tr("Invert Selection for All Layers"), parent=self.action_container)
        self.invert_all_action.setToolTip("<b>{}</b>".format(self.invert_all_action.text()))
        self.invert_all_action.setObjectName("actionMultiSelectInvert")
        self.invert_all_action.triggered.connect(self.invert_all)
        self.advanced_selection_tool_button.addAction(self.invert_all_action)

        self.select_by_expr_action = QAction(
            QIcon(":/images/themes/default/mIconExpressionSelect.svg"),
            self.tr("Select Features by Expression...") + disambiguator,
            parent=self.action_container,
        )
        self.select_by_expr_action.setToolTip("<b>{}</b>".format(self.select_by_expr_action.text()))
        self.select_by_expr_action.setObjectName("actionMultiSelectExpr")
        self.select_by_expr_action.triggered.connect(self.select_by_expression)
        self.advanced_selection_tool_button.addAction(self.select_by_expr_action)

        self.export_selection_action = QAction(
            QIcon(":/images/themes/default/mActionFileSave.svg"),
            self.tr("Export Selected Features...") + disambiguator,
            parent=self.action_container,
        )
        self.export_selection_action.setToolTip("<b>{}</b>".format(self.export_selection_action.text()))
        self.export_selection_action.setObjectName("actionMultiSelectExport")
        self.export_selection_action.triggered.connect(self.export_selected_features)
        self.advanced_selection_tool_button.addAction(self.export_selection_action)
        self.plugin_menu.addAction(self.export_selection_action)

        self.toolbar.addWidget(self.advanced_selection_tool_button)

        self.deselect_all_action = QAction(
            self.tr("Deselect Features from All Layers") + disambiguator, parent=self.action_container
        )
        self.deselect_all_action.setToolTip("<b>{}</b>".format(self.deselect_all_action.text()))
        self.deselect_all_action.setObjectName("actionDeselectAll")
        self.deselect_all_action.triggered.connect(self.deselect_all)
        self.toolbar.addAction(self.deselect_all_action)

        self.toolbar.addAction(self.settings_action)

        self.iface.mainWindow().addToolBar(self.toolbar)

        # Embedded actions
        self.embedded_selection_tool_button_action = None
        self.embedded_selection_tool_button = None
        self.embedded_advanced_tool_button_action = None
        self.embedded_advanced_tool_button = None

        self.on_color_changed()
        self.on_settings_changed()

        QgsGui.shortcutsManager().registerAllChildren(self.action_container)

    def unload(self):
        """Removes the plugin menu item and icon from QGIS GUI."""

        # Delete Settings dialog
        self.settings_dialog.deleteLater()

        # Remove menu from plugins menu
        self.iface.pluginMenu().removeAction(self.plugin_menu.menuAction())

        self.select_freehand_tool.deleteLater()
        self.select_polygon_tool.deleteLater()
        self.select_radius_tool.deleteLater()
        self.select_rect_tool.deleteLater()

        self.iface.mainWindow().removeToolBar(self.toolbar)
        self.toolbar.deleteLater()

        self.replace_default_action(False)

        try:
            QgsProject.instance().selectionColorChanged.disconnect(self.on_color_changed)
            QgsProject.instance().selectionColorChanged.disconnect(self.settings_dialog.on_project_color_changed)

        except AttributeError:  # QGIS < 3.10
            pass

        for action in self.action_container.children():
            action.deleteLater()

    def show_about(self):
        """Show the about dialog"""

        # Used to display plugin icon in the about message box
        bogus = QWidget(self.iface.mainWindow())
        bogus.setWindowIcon(QIcon(icon_path("icon.svg")))

        cfg = configparser.ConfigParser()
        cfg.read(os.path.join(os.path.dirname(__file__), "metadata.txt"))
        version = cfg.get("general", "version")
        homepage = cfg.get("general", "homepage")
        tracker = cfg.get("general", "tracker")
        repository = cfg.get("general", "repository")

        QMessageBox.about(
            bogus,
            self.tr("About Multilayer Select"),
            "<b>Version</b> {3}<br><br>"
            "<b>{4}</b> : <a href={0}>GitHub</a><br>"
            "<b>{5}</b> : <a href={1}>GitHub</a><br>"
            "<b>{6}</b> : <a href={2}>GitHub Pages</a>".format(
                repository,
                tracker,
                homepage,
                version,
                self.tr("Source code"),
                self.tr("Report issues"),
                self.tr("Documentation"),
            ),
        )

        bogus.deleteLater()

    def show_settings(self):
        """Show the settings dialog"""

        geometry = self.settings_dialog.geometry()

        # The first time the dialog is shown (y=0), explicitely set its geometry
        # which allow to restore the geometry on subsequent calls
        if geometry.y() == 0:
            self.settings_dialog.show()
            self.settings_dialog.raise_()
            self.settings_dialog.setGeometry(self.settings_dialog.geometry())
            return

        self.settings_dialog.show()
        self.settings_dialog.raise_()

    def on_color_changed(self):
        """Called when the selection color has changed. Replace every icon"""
        color = self.iface.mapCanvas().selectionColor()
        color = QColor.fromHsv(
            int(color.hue()),
            int(color.saturation() * 0.9),
            int(color.value() * 0.95),
            int(color.alpha()),
        )
        for i in range(len(self.select_actions)):
            path = self.actions_settings[i].icon
            icon = create_icon(path, color)
            self.select_actions[i].setIcon(icon)

        icon = create_icon(icon_path("deselectAll.svg"), color)
        self.deselect_all_action.setIcon(icon)

        icon = select_all_icon(color)
        self.select_all_action.setIcon(icon)

        icon = invert_selection_icon(color)
        self.invert_all_action.setIcon(icon)

        icon = expression_select_icon(color)
        self.select_by_expr_action.setIcon(icon)

    def on_settings_changed(self):
        """Called when any setting has changed"""
        if self.settings.value("show_settings", True, bool):
            self.toolbar.addAction(self.settings_action)
        else:
            self.toolbar.removeAction(self.settings_action)

        self.replace_default_action(self.settings.value("replace_actions", False, bool))

    def deselect_all(self):
        """Deselect every feature"""
        for layer in QgsProject.instance().mapLayers().values():
            if isinstance(layer, QgsVectorLayer):
                layer.removeSelection()
        update_status_message()

    def select_all(self):
        """Select all the features from every vector layer"""
        for layer in vector_layers():
            layer.selectAll()
        self.advanced_selection_tool_button.setDefaultAction(self.select_all_action)

        if self.embedded_advanced_tool_button:
            self.embedded_advanced_tool_button.setDefaultAction(self.select_all_action)

        update_status_message()

    def invert_all(self):
        """Invert the selection of every vector layer"""
        for layer in vector_layers():
            layer.invertSelection()
        self.advanced_selection_tool_button.setDefaultAction(self.invert_all_action)

        if self.embedded_advanced_tool_button:
            self.embedded_advanced_tool_button.setDefaultAction(self.invert_all_action)
        update_status_message()

    def select_by_expression(self):
        """Create and open the Expression builder dialog"""

        if self.expression_dialog:
            self.expression_dialog.deleteLater()
        self.expression_dialog = MultiLayerSelectionExpressionBuilder()
        self.expression_dialog.show()

        self.advanced_selection_tool_button.setDefaultAction(self.select_by_expr_action)

        if self.embedded_advanced_tool_button:
            self.embedded_advanced_tool_button.setDefaultAction(self.select_by_expr_action)
        update_status_message()

    def export_selected_features(self):
        """Export selected features from every selected vector layer as one layer"""

        selected_layers = [
            layer
            for layer in QgsProject.instance().mapLayers().values()
            if isinstance(layer, QgsVectorLayer) and layer.selectedFeatureCount() > 0
        ]

        if not selected_layers:
            QMessageBox.information(
                self.iface.mainWindow(),
                self.tr("Export Selected Features"),
                self.tr("No selected features were found in any vector layer."),
            )
            return

        export_layer, warning = self._combined_selection_layer(selected_layers)
        if not export_layer or not export_layer.isValid() or export_layer.featureCount() == 0:
            QMessageBox.warning(
                self.iface.mainWindow(),
                self.tr("Export Selected Features"),
                self.tr("Could not create a combined layer from the selected features."),
            )
            return

        export_layer.selectAll()

        dialog_options = getattr(
            getattr(QgsVectorLayerSaveAsDialog, "Option", QgsVectorLayerSaveAsDialog),
            "AllOptions",
        )
        dialog = QgsVectorLayerSaveAsDialog(export_layer, dialog_options, self.iface.mainWindow())
        dialog.setMapCanvas(self.iface.mapCanvas())
        dialog.setOnlySelected(True)
        dialog.setAddToCanvas(True)

        dialog_result = dialog.exec_() if hasattr(dialog, "exec_") else dialog.exec()
        if not dialog_result:
            return

        self.advanced_selection_tool_button.setDefaultAction(self.export_selection_action)
        if self.embedded_advanced_tool_button:
            self.embedded_advanced_tool_button.setDefaultAction(self.export_selection_action)

        filename = dialog.fileName()
        if not filename:
            return

        options = self._save_options_from_dialog(dialog, export_layer)
        result, message = self._write_layer(export_layer, filename, options)

        if result != QgsVectorFileWriter.NoError:
            QMessageBox.warning(
                self.iface.mainWindow(),
                self.tr("Export Selected Features"),
                message or self.tr("Export failed."),
            )
            return

        if dialog.addToCanvas():
            self._add_saved_layer_to_project(filename, options.layerName)

        message = self.tr("Exported {0} selected feature(s) to:\n{1}").format(export_layer.featureCount(), filename)
        if warning:
            message = "{}\n\n{}".format(message, warning)

        QMessageBox.information(
            self.iface.mainWindow(),
            self.tr("Export Selected Features"),
            message,
        )

    def _combined_selection_layer(self, selected_layers):
        """Create one memory layer containing all selected features"""

        crs = self._combined_layer_crs(selected_layers)
        wkb_type, mixed_geometry = self._combined_layer_wkb_type(selected_layers)
        uri = self._memory_layer_uri(wkb_type, crs)
        export_layer = QgsVectorLayer(uri, self.tr("Multilayer Selected Features"), "memory")

        fields, field_maps = self._combined_fields(selected_layers)
        provider = export_layer.dataProvider()
        provider.addAttributes(fields)
        export_layer.updateFields()

        features = []
        next_feature_id = 1
        for layer in selected_layers:
            transform = None
            if layer.crs().isValid() and crs.isValid() and layer.crs() != crs:
                transform = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance())

            for source_feature in layer.selectedFeatures():
                feature = QgsFeature(export_layer.fields())
                feature.setId(next_feature_id)
                next_feature_id += 1
                attributes = [None] * export_layer.fields().count()
                attributes[0] = layer.name()

                for source_index, destination_name in field_maps[layer.id()].items():
                    destination_index = export_layer.fields().indexFromName(destination_name)
                    attributes[destination_index] = source_feature.attributes()[source_index]

                if wkb_type != QgsWkbTypes.NoGeometry and source_feature.hasGeometry():
                    geometry = QgsGeometry(source_feature.geometry())
                    if transform:
                        geometry.transform(transform)
                    if not mixed_geometry and QgsWkbTypes.isMultiType(wkb_type):
                        geometry.convertToMultiType()
                    feature.setGeometry(geometry)

                feature.setAttributes(attributes)
                features.append(feature)

        provider.addFeatures(features)
        export_layer.updateExtents()

        warning = ""
        if mixed_geometry:
            warning = self.tr(
                "The selection contains mixed geometry types. The temporary export layer uses GeometryCollection; "
                "some formats may not support this."
            )

        return export_layer, warning

    def _combined_fields(self, selected_layers):
        """Return fields for the combined layer and a source-to-output field map"""

        fields = QgsFields()
        fields.append(QgsField("source_layer", QVariant.String))

        reserved_names = {"fid", "ogc_fid", "objectid"}
        used_names = {"source_layer": True, **{name: True for name in reserved_names}}
        field_by_name = {}
        field_maps = {}

        for layer in selected_layers:
            field_maps[layer.id()] = {}

            for index, field in enumerate(layer.fields()):
                name = self._safe_field_name(field.name())

                if name.lower() in reserved_names:
                    name = self._unique_field_name("{}_{}".format(layer.name(), field.name()), used_names)
                    output_field = QgsField(name, field.type(), field.typeName(), field.length(), field.precision())
                    fields.append(output_field)
                    field_by_name[name.lower()] = output_field
                    field_maps[layer.id()][index] = name

        for layer in selected_layers:
            for index, field in enumerate(layer.fields()):
                name = self._safe_field_name(field.name())
                if name.lower() in reserved_names:
                    continue

                existing_field = field_by_name.get(name.lower())
                if existing_field and existing_field.type() != field.type():
                    name = self._unique_field_name("{}_{}".format(layer.name(), field.name()), used_names)
                elif name.lower() not in used_names:
                    used_names[name.lower()] = True

                if name.lower() not in field_by_name:
                    output_field = QgsField(name, field.type(), field.typeName(), field.length(), field.precision())
                    fields.append(output_field)
                    field_by_name[name.lower()] = output_field

                field_maps[layer.id()][index] = name

        return fields, field_maps

    def _safe_field_name(self, field_name):
        """Return a simple output field name"""

        name = re.sub(r"[^0-9A-Za-z_]+", "_", field_name).strip("_")
        if not name:
            name = "field"
        if name[0].isdigit():
            name = "f_{}".format(name)
        return name[:60]

    def _unique_field_name(self, field_name, used_names):
        """Return a unique output field name"""

        name = self._safe_field_name(field_name)
        candidate = name
        suffix = 2
        while candidate.lower() in used_names:
            candidate = "{}_{}".format(name[:55], suffix)
            suffix += 1

        used_names[candidate.lower()] = True
        return candidate

    def _combined_layer_crs(self, selected_layers):
        """Return the CRS for the temporary combined layer"""

        for layer in selected_layers:
            if layer.crs().isValid():
                return layer.crs()

        return QgsProject.instance().crs()

    def _combined_layer_wkb_type(self, selected_layers):
        """Return a single WKB type for the temporary combined layer"""

        geometry_types = set()
        first_wkb_type = QgsWkbTypes.NoGeometry

        for layer in selected_layers:
            layer_wkb_type = layer.wkbType()
            geometry_type = QgsWkbTypes.geometryType(layer_wkb_type)
            if geometry_type == QgsWkbTypes.NullGeometry:
                continue

            geometry_types.add(geometry_type)
            if first_wkb_type == QgsWkbTypes.NoGeometry:
                first_wkb_type = layer_wkb_type

        if not geometry_types:
            return QgsWkbTypes.NoGeometry, False

        if len(geometry_types) > 1:
            return QgsWkbTypes.GeometryCollection, True

        return QgsWkbTypes.multiType(QgsWkbTypes.flatType(first_wkb_type)), False

    def _memory_layer_uri(self, wkb_type, crs):
        """Return a memory provider URI for the combined layer"""

        geometry_type = "None" if wkb_type == QgsWkbTypes.NoGeometry else QgsWkbTypes.displayString(wkb_type)
        if crs.isValid() and geometry_type != "None":
            return "{}?crs={}".format(geometry_type, crs.authid())
        return geometry_type

    def _save_options_from_dialog(self, dialog, layer):
        """Build vector writer options from QGIS' native save dialog"""

        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = dialog.format()
        options.fileEncoding = dialog.encoding()
        options.layerName = dialog.layerName()
        options.datasourceOptions = dialog.datasourceOptions()
        options.layerOptions = dialog.layerOptions()
        options.onlySelectedFeatures = dialog.onlySelected()
        options.actionOnExistingFile = dialog.creationActionOnExistingFile()
        options.forceMulti = dialog.forceMulti()
        options.includeZ = dialog.includeZ()
        options.symbologyExport = dialog.symbologyExport()
        options.symbologyScale = dialog.scale()

        selected_attributes = dialog.selectedAttributes()
        if selected_attributes:
            options.attributes = selected_attributes

        attribute_names = dialog.attributesExportNames()
        if attribute_names:
            options.attributesExportNames = attribute_names

        if not dialog.automaticGeometryType():
            options.overrideGeometryType = dialog.geometryType()

        if dialog.hasFilterExtent():
            options.filterExtent = dialog.filterExtent()

        if hasattr(options, "saveMetadata"):
            options.saveMetadata = dialog.persistMetadata()
            options.layerMetadata = layer.metadata()

        if dialog.crs().isValid() and layer.crs().isValid() and dialog.crs() != layer.crs():
            options.ct = QgsCoordinateTransform(layer.crs(), dialog.crs(), QgsProject.instance())

        return options

    def _write_layer(self, layer, filename, options):
        """Write one vector layer to disk"""

        try:
            result = QgsVectorFileWriter.writeAsVectorFormatV3(
                layer,
                filename,
                QgsProject.instance().transformContext(),
                options,
            )
        except AttributeError:
            result = QgsVectorFileWriter.writeAsVectorFormatV2(
                layer,
                filename,
                QgsProject.instance().transformContext(),
                options,
            )

        if isinstance(result, tuple):
            error_code = result[0]
            error_message = result[1] if len(result) > 1 else ""
            return error_code, error_message

        return result, ""

    def _add_saved_layer_to_project(self, filename, layer_name):
        """Add the saved export back into the project"""

        display_name = layer_name or os.path.splitext(os.path.basename(filename))[0]
        uri = "{}|layername={}".format(filename, layer_name) if layer_name else filename
        layer = QgsVectorLayer(uri, display_name, "ogr")

        if not layer.isValid() and layer_name:
            layer = QgsVectorLayer(filename, display_name, "ogr")

        if layer.isValid():
            QgsProject.instance().addMapLayer(layer)

    def replace_default_action(self, value):
        """Replace the default QGIS selection action with the multilayer ones

        Args:
            value (bool): If true, replace the actions, else put the multi actions
                inside their own toolbar
        """

        toolbar = self.iface.attributesToolBar()
        main_window = self.iface.mainWindow()
        main_window.findChild(QAction, "ActionSelect").setVisible(not value)
        main_window.findChild(QAction, "ActionSelection").setVisible(not value)
        main_window.findChild(QAction, "mActionDeselectAll").setVisible(not value)

        actiontable = main_window.findChild(QAction, "mActionOpenTable")
        actionform = main_window.findChild(QAction, "mActionSelectByForm")

        # Remove the multi layer tool buttons from the QGIS attribute toolbar
        toolbar.removeAction(self.embedded_selection_tool_button_action)
        toolbar.removeAction(self.embedded_advanced_tool_button_action)

        if value:
            # Create the QToolButtons that will be added to the default toolbar
            self.embedded_selection_tool_button = QToolButton()
            self.embedded_selection_tool_button.setPopupMode(QToolButton.MenuButtonPopup)

            # Add selection tools action to the button (Rect, Polygon, Radius, Freehand)
            self.embedded_selection_tool_button.addActions(self.select_actions)
            self.embedded_selection_tool_button.setDefaultAction(self.select_actions[0])

            self.embedded_advanced_tool_button = QToolButton()
            self.embedded_advanced_tool_button.setPopupMode(QToolButton.MenuButtonPopup)

            # Add Invert, Select All, Select from value and Select from expressions
            self.embedded_advanced_tool_button.addAction(self.select_all_action)
            self.embedded_advanced_tool_button.setDefaultAction(self.select_all_action)
            self.embedded_advanced_tool_button.addAction(self.invert_all_action)
            self.embedded_advanced_tool_button.addAction(self.select_by_expr_action)
            self.embedded_advanced_tool_button.addAction(self.export_selection_action)
            self.embedded_advanced_tool_button.addAction(actionform)

            self.embedded_selection_tool_button_action = toolbar.insertWidget(
                actiontable, self.embedded_selection_tool_button
            )
            self.embedded_advanced_tool_button_action = toolbar.insertWidget(
                actiontable, self.embedded_advanced_tool_button
            )

            # Add the deselect all action
            toolbar.insertAction(actiontable, self.deselect_all_action)

            # If the settigns is enabled add the show settings action
            if self.settings.value("show_settings", True, bool):
                toolbar.insertAction(actiontable, self.settings_action)
            else:
                toolbar.removeAction(self.settings_action)
            self.toolbar.hide()

        else:
            # Remove the multi actions from the default toolbar, and show
            # the custom toolbar
            self.embedded_selection_tool_button = None
            self.embedded_advanced_tool_button = None
            toolbar.removeAction(self.deselect_all_action)
            toolbar.removeAction(self.settings_action)
            self.toolbar.show()


class SelectAction:
    """Structure used to define a selection action"""

    def __init__(self, text, **kwargs):
        self.text = text
        self.tooltip = "<b>{}</b>".format(text)
        self.icon = icon_path("selectRectangle.svg")
        self.objectname = ""
        self.tool = None
        self.__dict__.update(kwargs)
