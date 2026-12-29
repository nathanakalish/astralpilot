"""Which regions somebody wants to have on the device, for the screen, the bridge and the daemon."""
import functools
from pathlib import Path

from openpilot.astralpilot.maps import files
from openpilot.astralpilot.maps.files import CANADA, REGION, USA, Files
from openpilot.common.params import Params

SMALL_WORDS = ("and", "of")
NAMES = {USA: "USA", CANADA: "Canada"}


def chosen_regions(params: Params) -> list[str]:
  regions = params.get("MapRegions")
  return [r for r in regions if isinstance(r, str) and REGION.fullmatch(r)] if isinstance(regions, list) else []


def choose(params: Params, regions: list[str], cellular: bool | None = None) -> None:
  """All of them from now on. States stay in it next to their whole country, for when that is taken off again. cellular: don't wait for Wi-Fi with what is
  missing now, None leaves that as it is"""
  if cellular is not None:  # first: nobody may load a new choice with the leave for the last one
    params.put_bool("MapsOverCellular", cellular, block=True)
  params.put("MapRegions", list(dict.fromkeys(regions)), block=True)


@functools.lru_cache(maxsize=1)
def _from_disk(folder: Path, changed: int) -> Files:
  return Files(folder)


def map_state(params: Params) -> dict:
  """What there is to choose, and how far it is: {} until the list has come. The daemon writes it while it runs. Without it, or as long as it
  hasn't noticed the last choice, what is on the disk is as good"""
  told, chosen = params.get("MapState"), chosen_regions(params)
  state = told if isinstance(told, dict) and told.get("countries") else {}  # an earlier version told it otherwise
  if state and state.get("regions") == chosen:
    return state
  try:
    saved = _from_disk(files.DIR, (files.DIR / "index.json").stat().st_mtime_ns).describe(chosen)
    if saved["countries"]:
      return {**saved, "metered": state.get("metered", False)}
  except OSError:
    pass
  if state:
    return state
  if not params.get_bool("MapList"):  # starts the daemon, which fetches it
    params.put_bool("MapList", True, block=True)
  return {}


def region_name(region: str) -> str:
  """New York, for new-york"""
  if region in NAMES:
    return f"All of {'the ' if region == USA else ''}{NAMES[region]}"
  return " ".join(w if w in SMALL_WORDS else w.capitalize() for w in region.split("-"))


def what_goes_on(state: dict, cellular: bool) -> str:
  """In one word, for what was chosen: "all" is here, "loading", or why not: "cellular", "offline", "failed", "full" """
  if state.get("size", 0) <= state.get("here", 0):
    return "all"
  if state.get("trouble"):
    return str(state["trouble"])
  return "cellular" if state.get("metered") and not cellular else "loading"


def describe(params: Params) -> dict | None:
  """For the bridge's page. None until the list has come"""
  state, chosen = map_state(params), chosen_regions(params)
  if not state:
    return None
  cellular = params.get_bool("MapsOverCellular")

  def told(region: str, size: int) -> dict:
    return {"id": region, "name": region_name(region), "size": size, "chosen": region in chosen}

  countries = [{"name": NAMES[c], "whole": told(c, part["size"]), "regions": [told(r, size) for r, size in part["sizes"].items()]}
               for c, part in state["countries"].items()]
  # a bridge from before there was more than one country looks for the first one here
  return {"date": state["date"] or None, "whole": countries[0]["whole"], "regions": countries[0]["regions"], "countries": countries, "size": state["size"],
          "here": state["here"], "state": what_goes_on(state, cellular) if chosen else "none", "cellular": cellular}


def change(params: Params, values: dict) -> str | None:
  """Returns why not, for the person who asked"""
  state, before, regions, cellular = map_state(params), chosen_regions(params), values.get("regions"), values.get("cellular", False)
  known = {r for c, part in state.get("countries", {}).items() for r in (c, *part["sizes"])}
  if set(values) - {"regions", "cellular"} or not isinstance(regions, list) or not all(isinstance(r, str) and r in known for r in regions) or \
     not isinstance(cellular, bool):
    return "The device doesn't recognize that map"
  # they load in the order in which they were chosen, and leave to use cellular holds for the others when one is taken off
  only_less = set(regions) < set(before)
  choose(params, [*(r for r in before if r in regions), *regions], None if only_less and not cellular else cellular)
  return None
