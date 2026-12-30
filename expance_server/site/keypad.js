// The guide's keypad (/help): the calculator's keys and what each does on every screen.
// Pick a group and the keys it uses stay lit; pick a key and only what that key does is
// listed. KEYS and SCREENS are all the data; the client's src/main.c is what they describe.
(() => {
  "use strict";
  const root = document.getElementById("keypad-app");
  if (!root) return;

  // [name, the letter it types]; rows as on the calculator, the arrow pad after [del]
  const KEYS = [
    ["y="], ["window"], ["zoom"], ["trace"], ["graph"],
    ["2nd"], ["mode"], ["del"], "pad",
    ["alpha"], ["X,T,θ,n"], ["stat"],
    ["math", "A"], ["apps", "B"], ["prgm", "C"], ["vars"], ["clear"],
    ["x⁻¹", "D"], ["sin", "E"], ["cos", "F"], ["tan", "G"], ["^", "H"],
    ["x²", "I"], [",", "J"], ["(", "K"], [")", "L"], ["÷", "M"],
    ["log", "N"], ["7", "O"], ["8", "P"], ["9", "Q"], ["×", "R"],
    ["ln", "S"], ["4", "T"], ["5", "U"], ["6", "V"], ["−", "W"],
    ["sto→", "X"], ["1", "Y"], ["2", "Z"], ["3"], ["+"],
    ["on"], ["0", "space"], ["."], ["(−)"], ["enter"],
  ];
  const PAD = ["◀", "▲", "▼", "▶"];
  const SPOKEN = { "▲": "up", "▼": "down", "◀": "left", "▶": "right", "×": "multiply", "÷": "divide",
    "+": "plus", "−": "minus", "(−)": "negative", "(": "open parenthesis", ")": "close parenthesis",
    ",": "comma", ".": "decimal point", "^": "power", "sto→": "store" };
  const GROUPS = [["all", "All keys"], ["nav", "Navigation"], ["ui", "UI / Ship control"],
    ["combat", "Combat"], ["misc", "Misc"]];

  // [screen, how to get there, [[group, keys, what they do], ...]]
  const SCREENS = [
    ["Flight", "", [
      ["nav", "▲ ▼", "Pitch. ▲ is nose up."],
      ["nav", "◀ ▶", "Yaw left and right."],
      ["nav", "4 6", "Roll left and right."],
      ["nav", "+ −", "Set speed up or down a step. In warp, the warp factor."],
      ["nav", "×", "Engage or drop warp."],
      ["nav", "÷", "All stop. Also drops warp and cancels the autopilot."],
      ["ui", "y=", "Dock at a station or orbit a planet in range, and leave orbit. Docked, it opens the station. With nothing in range, it opens the screen for building your own station."],
      ["ui", "window", "Systems: repairs, rebuilds and upgrades. Not during a fight."],
      ["ui", "zoom", "Switch between the chase camera and the cockpit."],
      ["ui", "trace", "Power."],
      ["ui", "graph", "The map."],
      ["combat", "2nd", "Fire the selected weapon group. Hold to keep firing."],
      ["combat", "alpha", "Fire at will: every weapon with your locked target in its arc empties at it."],
      ["combat", "mode", "Next weapon group."],
      ["combat", "X,T,θ,n", "Engage: lock the next contact and follow it in the combat mode you picked with 1, 2 or 3. Again to disengage."],
      ["combat", "1", "[OFFENSE] (Z80 mode) Orient the ship so the selected weapon group bears on the target."],
      ["combat", "2", "[OFFENSE] (eZ80 mode) Manual steering. Weapon groups with a target auto-cycle on."],
      ["combat", "3", "[DEFENSE] Orient the ship to face its strongest shields at the enemy."],
      ["combat", "math", "Scan the locked ship. Once a scan has worked, it opens what is known of the ship."],
      ["combat", "apps", "Multi-target on or off. Needs a sensor array's Targeting upgrade."],
      ["combat", "(", "Share the shields' charge equally between all sides."],
      ["combat", ")", "Keep the shields' charge on the sides facing the ships you have locked, until you press (."],
      ["combat", ".", "Point defense on or off: your lasers shoot down incoming rockets, darts and torpedoes by themselves. Needs a laser with the Efficiency upgrade."],
      ["misc", "sto→", "Film the battle you were just in, up to 30 seconds after it ends."],
      ["misc", "ln", "Chat."],
      ["misc", "log", "Console: past chat, alerts and messages."],
      ["misc", "clear", "Sign off. Your ship stays where you left it."],
    ]],
    ["Map: every page", "graph", [
      ["ui", "◀ ▶", "Turn the pages: Sector, Tactical, Missions."],
      ["ui", "graph clear", "Back to flight."],
    ]],
    ["Map: Sector", "graph", [
      ["ui", "▲ ▼", "Pick a planet, station or star."],
      ["ui", "enter", "Autopilot to it."],
      ["ui", "alpha", "Jump to it, with a QI Drive fitted."],
      ["ui", "+ −", "Zoom."],
      ["ui", "mode", "Galaxy grid."],
      ["ui", "2nd", "Long-range scan."],
      ["ui", "del", "Cancel the autopilot course."],
      ["ui", "trace", "Power."],
    ]],
    ["Map: Tactical", "graph", [
      ["ui", "▲ ▼", "Pick a ship."],
      ["ui", "enter", "Lock it and intercept it."],
      ["ui", "X,T,θ,n", "Lock it and engage it."],
      ["ui", "math", "Scan the locked ship."],
      ["ui", "alpha", "Cloak on or off, with a cloaking device fitted."],
      ["ui", "+ −", "Zoom."],
      ["ui", "2nd", "Long-range scan."],
      ["ui", "del", "Cancel the autopilot course."],
      ["ui", "trace", "Power."],
    ]],
    ["Map: Missions", "graph", [
      ["ui", "▲ ▼", "Pick a line."],
      ["ui", "enter", "Take the mission, or set the course it needs next."],
      ["ui", "del", "Press twice to give a planet mission up."],
    ]],
    ["Map: Galaxy grid", "graph mode", [
      ["ui", "▲ ▼ ◀ ▶", "Move the cursor."],
      ["ui", "enter", "Autopilot to that sector."],
      ["ui", "alpha", "Jump there, with a QI Drive fitted."],
      ["ui", "2nd", "Long-range scan."],
      ["ui", "del", "Cancel the autopilot course."],
      ["ui", "mode", "Back to the sector chart."],
      ["ui", "trace", "Power."],
    ]],
    ["Power", "trace", [
      ["ui", "▲ ▼", "Pick a system."],
      ["ui", "+ −", "Its level, 0 to 10."],
      ["ui", "enter", "Everything to 10."],
      ["ui", "÷", "All stop."],
      ["ui", "graph", "The map."],
      ["ui", "trace clear", "Back to flight."],
    ]],
    ["Station", "y=", [
      ["ui", "◀ ▶", "Switch tabs: Buy, Sell, Vault, Refit, Station."],
      ["ui", "stat", "On a module of your station: its stats and upgrades. Again: back."],
      ["ui", "▲ ▼", "Pick a row."],
      ["ui", "+ −", "Change an amount."],
      ["ui", "enter", "Do it: buy, sell, move, upgrade. On Refit's first row, open the shipyard."],
      ["ui", "del", "Empty the row, or take off what it lists."],
      ["ui", "y= clear", "Back to flight."],
    ]],
    ["Shipyard", "", [
      ["ui", "▲ ▼", "Pick a row: template, frame, then the slots of a section."],
      ["ui", "+ −", "Next or previous section of the ship."],
      ["ui", "◀ ▶", "Change what is in the row."],
      ["ui", "del", "Empty the slot."],
      ["ui", "alpha", "In a refit: add a slot, with a hardpoint kit."],
      ["ui", "enter", "Launch, or rebuild the ship."],
      ["ui", "clear", "Sign off, or go back from a refit."],
    ]],
    ["Systems", "window", [
      ["ui", "▲ ▼", "Pick the hull or a part."],
      ["ui", "enter", "Repair it."],
      ["ui", "+ −", "The alloy to rebuild it in."],
      ["ui", "2nd", "Rebuild it in that alloy."],
      ["ui", "del", "Stop the current job."],
      ["ui", "stat", "The part's stats and upgrades."],
      ["ui", "◀ ▶", "The Cargo tab, and back."],
      ["ui", "window clear", "Back to flight."],
    ]],
    ["Part", "window stat", [
      ["ui", "▲ ▼", "Pick an upgrade, or a round for a launcher."],
      ["ui", "enter", "Order the upgrade (docked), or load the round."],
      ["ui", "stat clear", "Back to Systems."],
    ]],
    ["Scan report", "math", [
      ["combat", "▲ ▼", "Scroll."],
      ["combat", "math clear", "Close it."],
    ]],
    ["Chat", "ln", [
      ["misc", "alpha", "Capitals, small letters, or digits and punctuation."],
      ["misc", "del", "Erase."],
      ["misc", "enter", "Send."],
      ["misc", "clear", "Empty the line, or close the window."],
    ]],
    ["Console", "log", [
      ["misc", "▲ ▼", "Scroll a line."],
      ["misc", "◀ ▶", "Scroll a page."],
      ["misc", "log clear", "Close it."],
    ]],
    ["Title, servers, connect", "", [
      ["misc", "▲ ▼", "Pick a line or a field."],
      ["misc", "enter", "Choose it, or connect."],
      ["misc", "1 2", "On the title screen: connect, quit."],
      ["misc", "alpha", "In a field: letters or digits."],
      ["misc", "del", "Erase, or forget the highlighted server."],
      ["misc", "clear", "Empty the field, go back, or quit."],
    ]],
  ];

  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };
  const split = s => s ? s.split(" ") : [];
  const kbds = (box, keys) => split(keys).forEach((k, i) => box.append(i ? " " : "", el("kbd", "", k)));

  const letters = new Map(), buttons = new Map(), home = new Map();
  for (const [g, keys] of SCREENS[0][2]) for (const k of split(keys)) home.set(k, g);

  let group = "all", key = "";

  // ---- the groups
  const tabs = el("div", "kp-tabs");
  tabs.setAttribute("role", "group");
  tabs.setAttribute("aria-label", "Key groups");
  const tabOf = new Map();
  for (const [id, name] of GROUPS) {
    const b = el("button", "kp-tab g-" + id, name);
    b.type = "button";
    b.addEventListener("click", () => { group = id; key = ""; show(); });
    tabOf.set(id, b);
    tabs.append(b);
  }

  // ---- the keys
  const pad = el("div", "kp-pad");
  const button = ([name, letter]) => {
    const b = el("button", "kp-key" + (home.has(name) ? " g-" + home.get(name) : ""));
    b.type = "button";
    b.append(el("span", "", name));
    if (letter) {
      const l = el("i", "", letter);
      l.setAttribute("aria-hidden", "true");
      b.append(l);
      letters.set(name, letter);
    }
    b.setAttribute("aria-label", (SPOKEN[name] || name) + " key");
    b.addEventListener("click", () => { key = key === name ? "" : name; show(); });
    buttons.set(name, b);
    return b;
  };
  for (const k of KEYS) {
    if (k !== "pad") { pad.append(button(k)); continue; }
    const arrows = el("div", "kp-arrows");
    for (const a of PAD) arrows.append(button([a]));
    pad.append(arrows);
  }

  // ---- the list
  const side = el("div", "kp-side"), head = el("p", "kp-head"), list = el("div", "kp-list");
  head.setAttribute("aria-live", "polite");
  list.tabIndex = 0;
  list.setAttribute("role", "region");
  list.setAttribute("aria-label", "What the keys do");
  side.append(head, list);

  function show() {
    const lit = new Set();
    list.textContent = "";
    for (const [screen, way, rows] of SCREENS) {
      // a key shows all it does, in every group
      const mine = rows.filter(([g, keys]) => key ? split(keys).includes(key) : group === "all" || g === group);
      if (!mine.length) continue;
      const h = el("h3", "", screen);
      if (way) {
        const from = el("small", "", "opens with ");
        kbds(from, way);
        h.append(from);
      }
      const dl = el("dl");
      for (const [g, keys, text] of mine) {
        const dt = el("dt", "g-" + g);
        kbds(dt, keys);
        dl.append(dt, el("dd", "", text));
        for (const k of split(keys)) lit.add(k);
      }
      list.append(h, dl);
    }
    if (key) {
      const l = letters.get(key);
      if (!lit.size) list.append(el("p", "", "Does nothing in the game's screens" + (l ? " but type." : ".")));
      if (l) list.append(el("p", "", l === "space" ? "Types a space when you enter text." : `Types ${l} when you enter text.`));
      lit.clear();
      lit.add(key);
    }
    list.scrollTop = 0;
    head.textContent = key ? `The ${SPOKEN[key] || key} key` : GROUPS.find(g => g[0] === group)[1];
    for (const [name, b] of buttons) {
      b.classList.toggle("dim", !lit.has(name));
      b.setAttribute("aria-pressed", String(name === key));
    }
    for (const [id, b] of tabOf) b.setAttribute("aria-pressed", String(!key && id === group));
  }

  const body = el("div", "kp-body");
  body.append(pad, side);
  root.append(tabs, body);
  show();
})();
