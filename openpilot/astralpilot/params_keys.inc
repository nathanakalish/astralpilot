    // Astralpilot's own settings: included at the end of the list in common/params_keys.h
    {"BlinkerPausesSteering", {PERSISTENT, BOOL, "1"}},
    {"BridgeCode", {CLEAR_ON_MANAGER_START | DONT_LOG, STRING}},
    {"BridgeLink", {PERSISTENT | DONT_LOG, JSON}},
    {"BridgePid", {PERSISTENT, INT}},
    {"BridgeState", {PERSISTENT | DONT_LOG, JSON}},
    {"LaneCentering", {PERSISTENT, BOOL, "0"}},
    {"PathColors", {PERSISTENT, BOOL, "1"}},
    {"RoadViewColor", {PERSISTENT, BOOL, "1"}},
    {"ScreenTheme", {PERSISTENT, INT, "1"}},  // 0: standard, 1: Pleiades
    {"SpeedLimitPid", {PERSISTENT, INT}},
    {"SpeedLimitSign", {PERSISTENT, INT, "0"}},  // 0: never, 1: when it changes, 2: always
    {"SteeringWithoutCruise", {PERSISTENT, BOOL, "0"}},
    {"TailscaleEnabled", {PERSISTENT, BOOL, "0"}},
    {"TailscalePid", {PERSISTENT, INT}},
    {"TailscaleSignOut", {CLEAR_ON_MANAGER_START, BOOL}},
    {"TailscaleState", {PERSISTENT | DONT_LOG, JSON}},
