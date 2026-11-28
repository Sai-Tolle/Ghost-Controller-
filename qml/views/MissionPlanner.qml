import QtQuick

// Standalone entry preserved for tests/direct loading; renders the unified
// MapScreen directly in planner mode with zero duplicated map/planner QML.
MapScreen {
    plannerMode: true
    onExitPlannerRequested: closeRequested()
}
