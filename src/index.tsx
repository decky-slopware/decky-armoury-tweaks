import {
  ButtonItem,
  PanelSection,
  PanelSectionRow,
  SliderField,
  ToggleField,
  staticClasses,
} from "@decky/ui";
import { callable, definePlugin, toaster } from "@decky/api";
import { useEffect, useState } from "react";
import { MdVibration } from "react-icons/md";

type Side = "left" | "right";

interface State {
  available: boolean;
  boot_sound: boolean | null;
  ranges?: Record<string, [number, number]>;
  link_motors: boolean;
  link_sticks: boolean;
  link_triggers: boolean;
  [key: string]: unknown;
}

const getState = callable<[], State>("get_state");
const updateSettings = callable<[changes: Record<string, number | boolean>], State>("update");
const resetController = callable<[], State>("reset_controller");
const setBootSound = callable<[enabled: boolean], State>("set_boot_sound");
const testRumble = callable<[], boolean>("test_rumble");

// Inner deadzones are kept below outer ones, so each slider only covers its half
const INNER_MAX = 40;
const OUTER_MIN = 60;
const ANTI_DEADZONE_MAX = 32;

function Content() {
  const [state, setState] = useState<State | null>(null);

  useEffect(() => {
    getState().then(setState);
  }, []);

  if (state === null) {
    return null;
  }

  if (!state.available) {
    return (
      <PanelSection>
        <PanelSectionRow>
          <div>No ROG Ally controller found.</div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  // A backend from an older version is still running until Decky restarts
  if (state.ranges === undefined) {
    return (
      <PanelSection>
        <PanelSectionRow>
          <div>Armoury Tweaks was updated. Restart Steam to finish updating.</div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  const num = (key: string) => state[key] as number;

  const update = async (changes: Record<string, number | boolean>) => {
    setState({ ...state, ...changes });
    setState(await updateSettings(changes));
  };

  // A slider for a left/right pair; when linked it sets both sides at once
  const pairSlider = (
    prefix: string,
    linked: boolean,
    label: string,
    min: number,
    max: number,
    step: number,
    sideLabels: Record<Side, string> = { left: "Left", right: "Right" },
  ) => {
    if (linked) {
      return (
        <PanelSectionRow key={prefix}>
          <SliderField
            label={label}
            value={num(`${prefix}_left`)}
            min={min}
            max={max}
            step={step}
            showValue
            onChange={(value) => update({ [`${prefix}_left`]: value, [`${prefix}_right`]: value })}
          />
        </PanelSectionRow>
      );
    }
    return (["left", "right"] as Side[]).map((side) => (
      <PanelSectionRow key={`${prefix}_${side}`}>
        <SliderField
          label={`${label} (${sideLabels[side]})`}
          value={num(`${prefix}_${side}`)}
          min={min}
          max={max}
          step={step}
          showValue
          onChange={(value) => update({ [`${prefix}_${side}`]: value })}
        />
      </PanelSectionRow>
    ));
  };

  // Turning a link toggle on copies the left values to the right side
  const linkToggle = (flag: string, label: string, prefixes: string[]) => (
    <PanelSectionRow>
      <ToggleField
        label={label}
        checked={state[flag] as boolean}
        onChange={(linked) => {
          const changes: Record<string, number | boolean> = { [flag]: linked };
          if (linked) {
            for (const prefix of prefixes) {
              changes[`${prefix}_right`] = num(`${prefix}_left`);
            }
          }
          update(changes);
        }}
      />
    </PanelSectionRow>
  );

  return (
    <>
      <PanelSection title="Vibration">
        {linkToggle("link_motors", "Link motors", ["vibration"])}
        {pairSlider("vibration", state.link_motors, "Intensity", 0, 100, 5, {
          left: "left, strong",
          right: "right, weak",
        })}
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={async () => {
              if (!(await testRumble())) {
                toaster.toast({ title: "Armoury Tweaks", body: "Could not find the gamepad to test" });
              }
            }}
          >
            Test rumble
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Sticks">
        {linkToggle("link_sticks", "Same for both sticks", ["stick_inner", "stick_outer", "stick_anti"])}
        {pairSlider("stick_inner", state.link_sticks, "Inner deadzone", 0, INNER_MAX, 1)}
        {pairSlider("stick_outer", state.link_sticks, "Outer deadzone", OUTER_MIN, 100, 1)}
        {pairSlider("stick_anti", state.link_sticks, "Anti-deadzone", 0, state.ranges["stick_anti_left"]?.[1] ?? ANTI_DEADZONE_MAX, 1)}
      </PanelSection>

      <PanelSection title="Triggers">
        {linkToggle("link_triggers", "Same for both triggers", ["trigger_inner", "trigger_outer"])}
        {pairSlider("trigger_inner", state.link_triggers, "Inner deadzone", 0, INNER_MAX, 1)}
        {pairSlider("trigger_outer", state.link_triggers, "Outer deadzone", OUTER_MIN, 100, 1)}
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={async () => setState(await resetController())}>
            Reset sticks and triggers
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      {state.boot_sound !== null && (
        <PanelSection title="System">
          <PanelSectionRow>
            <ToggleField
              label="Boot sound"
              checked={state.boot_sound}
              onChange={async (enabled) => setState(await setBootSound(enabled))}
            />
          </PanelSectionRow>
        </PanelSection>
      )}
    </>
  );
}

export default definePlugin(() => ({
  name: "Armoury Tweaks",
  titleView: <div className={staticClasses.Title}>Armoury Tweaks</div>,
  content: <Content />,
  icon: <MdVibration />,
}));
