import {
  ButtonItem,
  DropdownItem,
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
  fans_available?: boolean;
  fan_mode?: string;
  fan_link?: boolean;
  fan_temps?: number[];
  fan_custom_cpu?: number[];
  fan_custom_gpu?: number[];
  [key: string]: unknown;
}

interface FanStatus {
  rpm: Record<string, number | null>;
  temp: number | null;
  tdp: number | null;
  tdp_preset: string;
}

type Changes = Record<string, number | boolean | string | number[]>;

const getState = callable<[], State>("get_state");
const updateSettings = callable<[changes: Changes], State>("update");
const resetController = callable<[], State>("reset_controller");
const setBootSound = callable<[enabled: boolean], State>("set_boot_sound");
const testRumble = callable<[], boolean>("test_rumble");
const getFans = callable<[], FanStatus>("get_fans");

const FAN_MODES = [
  { data: "firmware", label: "Firmware default" },
  { data: "auto_tdp", label: "Match TDP (ASUS curves)" },
  { data: "asus_silent", label: "ASUS Silent" },
  { data: "asus_performance", label: "ASUS Performance" },
  { data: "asus_turbo", label: "ASUS Turbo" },
  { data: "custom", label: "Custom" },
];

// Inner deadzones are kept below outer ones, so each slider only covers its half
const INNER_MAX = 40;
const OUTER_MIN = 60;
const ANTI_DEADZONE_MAX = 32;
const FAN_POLL_MS = 2000;

function FanReadout({ showTdp }: { showTdp: boolean }) {
  const [status, setStatus] = useState<FanStatus | null>(null);

  useEffect(() => {
    let active = true;
    const poll = async () => {
      const result = await getFans();
      if (active) setStatus(result);
    };
    poll();
    const timer = setInterval(poll, FAN_POLL_MS);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);

  if (status === null) return null;
  const rpm = (name: string) => (status.rpm[name] == null ? "–" : `${status.rpm[name]} rpm`);
  const preset = FAN_MODES.find((mode) => mode.data === status.tdp_preset)?.label ?? status.tdp_preset;
  return (
    <PanelSectionRow>
      <div>
        CPU fan {rpm("cpu")} · GPU fan {rpm("gpu")}
        {status.temp !== null && ` · ${status.temp} °C`}
        {showTdp && (
          <div>
            Using {preset} for {status.tdp ?? "?"} W
          </div>
        )}
      </div>
    </PanelSectionRow>
  );
}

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

  const update = async (changes: Changes) => {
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
          const changes: Changes = { [flag]: linked };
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

      {state.fans_available && (
        <PanelSection title="Fans">
          <FanReadout showTdp={state.fan_mode === "auto_tdp"} />
          <PanelSectionRow>
            <DropdownItem
              label="Fan curve"
              rgOptions={FAN_MODES}
              selectedOption={state.fan_mode}
              onChange={(option) => update({ fan_mode: option.data as string })}
            />
          </PanelSectionRow>
          {state.fan_mode === "custom" && (
            <>
              <PanelSectionRow>
                <ToggleField
                  label="Same curve for both fans"
                  checked={state.fan_link ?? true}
                  onChange={(linked) => update({ fan_link: linked })}
                />
              </PanelSectionRow>
              {(state.fan_link ? ["cpu"] : ["cpu", "gpu"]).map((fan) => {
                const key = `fan_custom_${fan}`;
                const curve = (state[key] as number[]) ?? [];
                return (state.fan_temps ?? []).map((temp, index) => (
                  <PanelSectionRow key={`${fan}_${temp}`}>
                    <SliderField
                      label={state.fan_link ? `${temp} °C` : `${fan.toUpperCase()} fan, ${temp} °C`}
                      value={curve[index]}
                      min={0}
                      max={100}
                      step={5}
                      showValue
                      onChange={(value) => {
                        const next = [...curve];
                        next[index] = value;
                        update({ [key]: next });
                      }}
                    />
                  </PanelSectionRow>
                ));
              })}
              <PanelSectionRow>
                <div>
                  Speeds never drop as temperature rises. The firmware changes fan speed slowly, so a new
                  curve can take a while to settle.
                </div>
              </PanelSectionRow>
            </>
          )}
        </PanelSection>
      )}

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
