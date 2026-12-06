// Locks of the movement buttons (spec 8), shared by the PC UI (jog.js) and the phone page (remote.js).
// seizuLocks(state, cal) returns which buttons are free. cal = {stepKey, active} describes the displayed
// calibration procedure. If cal is missing, the procedure from the state applies (calibration_step, calibration_flow).
// Rules: without a state, during a job and during homing (homing) everything is locked. Without a connection everything is locked (offline).
// Position unknown: only free the knife (while lift_available) and homing. Reference valid, position
// unknown: also free the knife and park. In the step z.jog_to_contact only the Z buttons are free.
// With the cutter removed (cutter_removed) parking is locked (parkNoCutter) because it ends the mode.
(function () {
  "use strict";

  function isDone(step) {
    return !!step && Array.isArray(step.actions) && step.actions.length === 1 && step.actions[0] === "done";
  }

  // Procedure from the state if the caller has no displayed procedure of its own (phone page).
  function calFromState(s) {
    const step = s.calibration_step || null;
    const flow = s.calibration_flow || null;
    return { stepKey: step ? step.key : null, active: flow !== null && !isDone(step) };
  }

  function seizuLocks(s, cal) {
    const none = {
      xy: false, z: false, lift: false, park: false, parkNoCutter: false, home: false, maint: false,
      liftExhausted: false, offline: false, zOnly: false,
    };
    if (!s) return none;
    const c = cal || calFromState(s);
    const calStep = c.stepKey || null;
    const calActive = !!c.active;
    if (s.job_active) return none;
    // During homing (G28 until the end of the countdown or "Printer stands still") everything is locked, home included.
    if (s.homing) return none;
    // Without a connection every movement fails, freeing the knife and homing included.
    if (!s.connected) return { ...none, offline: true };
    const zOnly = calStep === "z.jog_to_contact";
    const known = s.position_state === "known";
    const homed = known || s.position_state === "xy_unknown";
    const removed = !!s.cutter_removed;
    const parkAllowed = homed && !zOnly;
    return {
      xy: known && !zOnly,
      z: known,
      lift: !!s.lift_available && !zOnly,
      // During the offset measurement without cutter parking ends the mode, afterwards no finish is possible.
      park: parkAllowed && !removed,
      parkNoCutter: parkAllowed && removed,
      // During a calibration procedure homing does not start on the side, only after cancel.
      home: !zOnly && !calActive,
      maint: known && !zOnly,
      liftExhausted: !s.lift_available,
      offline: false,
      zOnly,
    };
  }

  window.seizuLocks = seizuLocks;
})();
