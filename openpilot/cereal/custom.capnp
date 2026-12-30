using Cxx = import "/include/c++.capnp";
$Cxx.namespace("cereal");

@0xb526ba661d550a59;

# custom.capnp: a home for empty structs reserved for custom forks
# These structs are guaranteed to remain reserved and empty in mainline
# cereal, so use these if you want custom events in your fork.

# DO rename the structs
# DON'T change the identifier (e.g. @0x81c2f05a394cf4af)

struct CustomReserved0 @0x81c2f05a394cf4af {
}

struct CustomReserved1 @0xaedffd8f31e7b55d {
}

struct CustomReserved2 @0xf35cc4560bbf6ec2 {
}

struct CustomReserved3 @0xda96579883444c35 {
}

struct CustomReserved4 @0x80ae746ee2596b11 {
}

struct CustomReserved5 @0xa5cd762cd951a455 {
}

struct CustomReserved6 @0xf98d843bfd7004a3 {
}

struct CustomReserved7 @0xb86e6369214c01c8 {
}

struct CustomReserved8 @0xf416ec09499d9d19 {
}

struct CustomReserved9 @0xa1680744031fdb2d {
}

struct CustomReserved10 @0xcb9fd56c7057593a {
}

struct AstralpilotState @0xc2243c65e0340384 {
  # from selfdrived, only for the cars openpilot/astralpilot/driving is made for
  steering @0 :Bool;  # openpilot steers
  steeringAlone @1 :Bool;  # with cruise off
  steeringWanted @2 :Bool;  # the driver has it switched on
  steeringWaiting @3 :Waiting;  # switched on, but not now
  steeringSeparate @4 :Bool;  # it can be switched apart from cruise
  laneCentering @5 :Bool;  # the driver wants the car in the middle of its lane

  enum Waiting {
    no @0;
    blinker @1;
    car @2;  # a door, the lever, ...
  }
}

struct AstralpilotPandaState @0x9ccdc8676701b412 {
  steeringAloneAllowed @0 :Bool;  # the panda takes steering with cruise off right now
}

struct AstralpilotCommand @0xcd96dafb67a082d0 {
  # from the screen
  toggleSteering @0 :Bool;
}

struct AstralpilotMap @0xb057204d7deadf3f {
  # about the road the car is on, while somebody wants to know its speed limit or name
  state @0 :State;
  speedLimit @1 :Float32;  # m/s, 0: not known
  roadName @2 :Text;  # empty without one
  speedLimitIsKmh @3 :Bool;  # what the signs along this road say, else mph
  freeway @4 :Bool;  # or a road much like one

  enum State {
    road @0;
    noRoad @1;  # none of the map's roads
    noMap @2;  # no map of this area on the device
    noPosition @3;
  }
}

struct AstralpilotCruise @0xbd443b539493bc68 {
  # from card, about a set speed that follows the speed limit
  mode @0 :Mode;
  speedLimit @1 :Float32;  # m/s, the one that counts. 0: not known
  setSpeed @2 :Float32;  # m/s, as on the dash
  offered @3 :Float32;  # m/s, the set speed after a tap toward it. 0: nothing to say yes to
  byMap @4 :Bool;  # the set speed changed last with the limit, not by the driver's hand
  offset @5 :Int8;
  offsetIsPercent @6 :Bool;  # else mph
  atLimit @7 :Bool;  # the set speed is the limit with the offset
  hint @8 :Hint;  # what the buttons can do now
  carSetSpeed @9 :Float32;  # m/s, the car's own: setSpeed is never above it

  enum Mode {
    off @0;
    ask @1;
    automatic @2;
  }

  enum Hint {
    none @0;
    pressToGoFaster @1;  # the limit allows more than the car's own set speed
    holdToGoFaster @2;  # a tap on RES was for the car's own set speed only, which counts for faster limits later
  }
}

struct CustomReserved16 @0xfc6241ed8877b611 {
}

struct CustomReserved17 @0xa30662f84033036c {
}

struct CustomReserved18 @0xc86a3d38d13eb3ef {
}

struct CustomReserved19 @0xa4f1eb3323f5f582 {
}
