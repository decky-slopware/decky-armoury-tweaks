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

interface State {
  available: boolean;
  vibration_left: number;
  vibration_right: number;
  link_motors: boolean;
}

const getState = callable<[], State>("get_state");
const setVibration = callable<[left: number, right: number], State>("set_vibration");
const setLinkMotors = callable<[linked: boolean], State>("set_link_motors");
const testRumble = callable<[], boolean>("test_rumble");

function VibrationSection() {
  const [state, setState] = useState<State | null>(null);

  useEffect(() => {
    getState().then(setState);
  }, []);

  if (state === null) {
    return null;
  }

  if (!state.available) {
    return (
      <PanelSection title="Vibration">
        <PanelSectionRow>
          <div>No ROG Ally controller found.</div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  const update = async (left: number, right: number) => {
    setState({ ...state, vibration_left: left, vibration_right: right });
    setState(await setVibration(left, right));
  };

  return (
    <PanelSection title="Vibration">
      <PanelSectionRow>
        <ToggleField
          label="Link motors"
          checked={state.link_motors}
          onChange={async (linked) => {
            setState(await setLinkMotors(linked));
            if (linked && state.vibration_right !== state.vibration_left) {
              await update(state.vibration_left, state.vibration_left);
            }
          }}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <SliderField
          label={state.link_motors ? "Intensity" : "Left motor (strong)"}
          value={state.vibration_left}
          min={0}
          max={100}
          step={5}
          showValue
          onChange={(value) =>
            update(value, state.link_motors ? value : state.vibration_right)
          }
        />
      </PanelSectionRow>
      {!state.link_motors && (
        <PanelSectionRow>
          <SliderField
            label="Right motor (weak)"
            value={state.vibration_right}
            min={0}
            max={100}
            step={5}
            showValue
            onChange={(value) => update(state.vibration_left, value)}
          />
        </PanelSectionRow>
      )}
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
  );
}

export default definePlugin(() => ({
  name: "Armoury Tweaks",
  titleView: <div className={staticClasses.Title}>Armoury Tweaks</div>,
  content: <VibrationSection />,
  icon: <MdVibration />,
}));
