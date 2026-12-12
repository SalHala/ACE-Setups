APEX // EVO TELEMETRY
=====================

Live telemetry, lap recording and setup advice for Assetto Corsa EVO.
Everything runs on your PC. Nothing is uploaded.

NEEDS
  - Windows, with AC EVO
  - Python 3.10 or newer (https://www.python.org/downloads/, tick "Add python.exe to PATH")
    No extra packages are needed.

START
  0. If you downloaded the zip: right-click it > Extract All, and open the extracted folder.
  1. Double-click "Start Telemetry.bat". A console window opens, followed by the
     dashboard in your browser (http://127.0.0.1:8765).
  2. Start AC EVO and drive. The dashboard connects on its own.
  3. Leave the console window open while you drive. Close it to stop.

  Or click "Live telemetry" at the top of the Setup hub (the program must be running).

  Tip: put the dashboard on a second monitor while you drive. It only accepts connections from
  this PC, on purpose.

THE FIVE TABS
  Live            Speed, gear, RPM, inputs, tyre temps (outer/middle/inner), pressures, brake temps,
                  lap timing and delta, fuel, track map and G-force.
  Lap report      After every lap a pop-up shows the lap time, the biggest time loss and the top
                  setup change. The full report cuts the lap into corners (T1, T2 ... from braking
                  point to the next braking point) and compares each one to your fastest valid lap
                  with that car on that track, from any session:
                    - time lost or gained per corner, split into entry (to the apex) and exit
                    - why: braking point, brake pressure, trail braking, minimum speed, coasting,
                      throttle pickup, exit speed
                    - car behaviour per corner: oversteer (counter-steer), lock-ups, wheelspin, TC/ABS,
                      and understeer/oversteer from slip angles
                    - setup suggestions from patterns across corners (slow vs fast), tyres, ride height
                    - an "optimal lap" built from your best version of each corner this session
                  Spins and offs (over 2.5 s lost in one corner) are flagged and left out of the advice.
                  The page also has: a track map coloured by where you gain and lose time, with corner
                  bubbles; a replay that races your lap against a ghost of your best (space bar to
                  play, 1x-16x, scrub bar); a gap-to-best graph around the lap (hover to scrub);
                  sector times (violet = session best); a pace score; and a close-up of any corner
                  with speed, throttle and brake against your best.
  Laps            Every lap is saved automatically. Click a lap to see it; click REF on another lap
                  to compare: speed, time delta, throttle/brake, steering and gear by distance, plus
                  a map showing where you gain or lose speed. Scroll to zoom, drag to pan.
  Setup analysis  Reads your recorded laps and suggests setup changes: camber (tyre temp spread),
                  cold pressures (hot psi), balance by corner phase (entry/mid/exit, slow/fast),
                  brake bias (lock-ups), TC (wheelspin), ride height (bottoming).
                  Set your target pressure window for each car on the left.
  Raw data        Every value the game shares, live. Use it to check numbers against the HUD.

LAP REPORT FROM THE COMMAND LINE
  python lap_coach.py                     newest lap of the newest session
  python lap_coach.py <session> --lap 3   a given lap  (--all for every lap, --json for raw data)

OTHER LAUNCHERS
  "Probe (check data).bat"  Console readout of the key values. Use it to confirm the numbers
                            match the in-game HUD. Press S to save a snapshot file, Q to quit.
  "Demo (no game).bat"      Runs everything with a simulated car, so you can try the
                            dashboard without the game.

WHERE LAPS ARE SAVED
  sessions\<date>_<car>_<track>\lap_NNN.json  (next to this file). Delete a folder to remove a session.

GOOD TO KNOW
  - AC EVO is in early access. The memory layout comes from the community, and a game update may
    change it. If values look wrong, run the probe, save a snapshot (S), and compare it with the HUD.
  - The setup advice is based on rules of thumb. Change one thing at a time and drive 3 laps to judge it.
  - Command-line options: --port 8765  --no-browser  --data <folder>  --demo  --probe
