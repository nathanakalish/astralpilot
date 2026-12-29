    // Astralpilot's own settings: included at the end of the list in common/params_keys.h
    {"BlinkerPausesSteering", {PERSISTENT, BOOL, "1"}},
    {"BridgeCode", {CLEAR_ON_MANAGER_START | DONT_LOG, STRING}},
    {"BridgeLink", {PERSISTENT | DONT_LOG, JSON}},
    {"BridgePid", {PERSISTENT, INT}},
    {"BridgeState", {PERSISTENT | DONT_LOG, JSON}},
    {"CabinView", {PERSISTENT, INT, "0"}},  // 0: off, 1: while parked, 2: always
    {"CommaConnection", {PERSISTENT, BOOL, "1"}},
    {"LaneCentering", {PERSISTENT, BOOL, "0"}},
    {"LookAround", {CLEAR_ON_MANAGER_START | CLEAR_ON_IGNITION_ON, BOOL}},
    {"MapList", {CLEAR_ON_MANAGER_START, BOOL}},
    {"MapRegions", {PERSISTENT, JSON}},
    {"MapState", {CLEAR_ON_MANAGER_START | DONT_LOG, JSON}},
    {"MapsOverCellular", {PERSISTENT, BOOL}},
    {"MatchSpeedometer", {PERSISTENT, BOOL, "0"}},
    {"Offroad_UpdateUndone", {CLEAR_ON_MANAGER_START, JSON}},
    {"PathColors", {PERSISTENT, BOOL, "1"}},
    {"QuietMode", {PERSISTENT, BOOL, "0"}},
    {"RoadViewColor", {PERSISTENT, BOOL, "1"}},
    {"ScreenTheme", {PERSISTENT, INT, "1"}},  // 0: standard, 1: Pleiades
    {"SpeedLimitCruise", {PERSISTENT, INT, "0"}},  // 0: off, 1: ask first, 2: automatic
    {"SpeedLimitOffset", {PERSISTENT, INT, "3"}},  // which of driving/limit_cruise.py's OFFSETS. 3: none
    {"SpeedLimitOffsetUnit", {PERSISTENT, INT, "0"}},  // 0: mph, 1: percent
    {"SpeedLimitPid", {PERSISTENT, INT}},
    {"SpeedLimitSign", {PERSISTENT, INT, "0"}},  // 0: never, 1: when it changes, 2: always
    {"SteeringWithoutCruise", {PERSISTENT, BOOL, "0"}},
    {"StreetName", {PERSISTENT, BOOL, "0"}},
    {"TailscaleEnabled", {PERSISTENT, BOOL, "0"}},
    {"TailscalePid", {PERSISTENT, INT}},
    {"TailscaleSignOut", {CLEAR_ON_MANAGER_START, BOOL}},
    {"TailscaleState", {PERSISTENT | DONT_LOG, JSON}},
    {"UndoneUpdate", {PERSISTENT, JSON}},
