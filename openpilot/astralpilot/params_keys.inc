    // Astralpilot's own settings: included at the end of the list in common/params_keys.h
    {"RoadViewColor", {PERSISTENT, BOOL, "1"}},
    {"ScreenTheme", {PERSISTENT, INT, "1"}},  // 0: standard, 1: Pleiades
    {"TailscaleEnabled", {PERSISTENT, BOOL, "0"}},
    {"TailscalePid", {PERSISTENT, INT}},
    {"TailscaleSignOut", {CLEAR_ON_MANAGER_START, BOOL}},
    {"TailscaleState", {PERSISTENT | DONT_LOG, JSON}},
