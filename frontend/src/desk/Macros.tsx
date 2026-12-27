import { useEffect, useState } from "react";
import { comboOf } from "./keys";
import type { Macro, MacroStep } from "./types";

// Custom buttons: named step lists the desk runs in order on the active symbol.
const STEP_CHOICES: { label: string; step: MacroStep }[] = [
  { label: "Sell 20%", step: { do: "sell", pct: 20 } },
  { label: "Sell 25%", step: { do: "sell", pct: 25 } },
  { label: "Sell 33%", step: { do: "sell", pct: 33 } },
  { label: "Sell 50%", step: { do: "sell", pct: 50 } },
  { label: "Sell 66%", step: { do: "sell", pct: 66 } },
  { label: "Sell 75%", step: { do: "sell", pct: 75 } },
  { label: "Sell all", step: { do: "sell", pct: 100 } },
  { label: "Stop to cost", step: { do: "stop", at: "be" } },
  { label: "Stop under low of day", step: { do: "stop", at: "lod" } },
  { label: "Stop under day midpoint", step: { do: "stop", at: "mid" } },
  { label: "Stop under 3-day low", step: { do: "stop", at: "l3" } },
  { label: "Stop under 10 EMA", step: { do: "stop", at: "ema10" } },
  { label: "Stop under 20 EMA", step: { do: "stop", at: "ema20" } },
  { label: "Trail on 10 EMA", step: { do: "trail", mode: "ema10" } },
  { label: "Trail on 20 EMA", step: { do: "trail", mode: "ema20" } },
  { label: "Trail off", step: { do: "trail", mode: "off" } },
  { label: "Cancel entries", step: { do: "cancel_entries" } },
  { label: "Flatten", step: { do: "flatten" } },
];
const ARM_MS = 3000;

function stepLabel(step: MacroStep): string {
  return STEP_CHOICES.find((choice) => JSON.stringify(choice.step) === JSON.stringify(step))?.label ?? step.do;
}

type Props = {
  macros: Macro[];
  disabled: boolean;
  confirm: boolean;
  onRun: (id: string) => void;
  onSave: (macro: Omit<Macro, "lines">) => void;
  onDelete: (id: string) => void;
};

export function MacroButtons(props: Props) {
  const [editing, setEditing] = useState(false);
  const [armed, setArmed] = useState("");
  useEffect(() => {
    if (!armed) return;
    const timer = window.setTimeout(() => setArmed(""), ARM_MS);
    return () => window.clearTimeout(timer);
  }, [armed]);

  function run(id: string) {
    // With "Confirm before sending" on, a button needs a second click.
    if (props.confirm && armed !== id) {
      setArmed(id);
      return;
    }
    setArmed("");
    props.onRun(id);
  }

  return (
    <div className="key-group macro-group">
      <div className="section-head" style={{ margin: 0 }}>
        <span className="label">My buttons</span>
        <button className="link" onClick={() => setEditing((value) => !value)}>
          {editing ? "Done" : props.macros.length ? "Edit" : "Make one"}
        </button>
      </div>
      {props.macros.length ? (
        <div className="keys macro-keys">
          {props.macros.map((macro) => (
            <button
              key={macro.id}
              className={`key macro ${armed === macro.id ? "armed" : ""}`}
              disabled={props.disabled}
              title={macro.lines.join(" → ")}
              onClick={() => run(macro.id)}
            >
              <span>{armed === macro.id ? "Click again" : macro.name}</span>
              <small>{macro.key ? <kbd>{macro.key}</kbd> : macro.lines.length > 1 ? `${macro.lines.length} steps` : macro.lines[0]}</small>
            </button>
          ))}
        </div>
      ) : !editing ? (
        <p className="quiet">One click for a routine, e.g. sell 33% and move the stop to cost.</p>
      ) : null}
      {editing ? (
        <div className="macro-editor">
          {props.macros.map((macro) => (
            <MacroForm key={macro.id} macro={macro} onSave={props.onSave} onDelete={() => props.onDelete(macro.id)} />
          ))}
          <MacroForm key={`new-${props.macros.length}`} onSave={props.onSave} />
        </div>
      ) : null}
    </div>
  );
}

function MacroForm(props: { macro?: Macro; onSave: (macro: Omit<Macro, "lines">) => void; onDelete?: () => void }) {
  const [name, setName] = useState(props.macro?.name ?? "");
  const [key, setKey] = useState(props.macro?.key ?? "");
  const [steps, setSteps] = useState<MacroStep[]>(props.macro?.steps ?? []);
  const fresh = !props.macro;
  return (
    <form
      className="macro-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (!name.trim() || !steps.length) return;
        props.onSave({ id: props.macro?.id ?? "", name: name.trim(), key, steps });
        if (fresh) {
          setName("");
          setKey("");
          setSteps([]);
        }
      }}
    >
      <div className="macro-row">
        <input aria-label="Button name" placeholder={fresh ? "New button name" : "Name"} maxLength={24} value={name} onChange={(event) => setName(event.target.value)} />
        <input
          aria-label="Hotkey"
          className="macro-key"
          placeholder="Hotkey"
          readOnly
          value={key}
          title="Click, then press the key combination. Backspace clears it."
          onKeyDown={(event) => {
            event.preventDefault();
            event.stopPropagation();
            if (event.key === "Backspace" || event.key === "Delete") {
              setKey("");
              return;
            }
            const combo = comboOf(event.nativeEvent);
            if (combo) setKey(combo);
          }}
        />
      </div>
      <ol className="macro-steps">
        {steps.map((step, index) => (
          <li key={`${index}-${step.do}`}>
            {stepLabel(step)}
            <button type="button" className="x" aria-label="Remove step" onClick={() => setSteps(steps.filter((_item, at) => at !== index))}>
              ✕
            </button>
          </li>
        ))}
      </ol>
      <div className="macro-row">
        <select
          aria-label="Add a step"
          value=""
          onChange={(event) => {
            const choice = STEP_CHOICES[Number(event.target.value)];
            if (choice && steps.length < 6) setSteps([...steps, choice.step]);
          }}
        >
          <option value="">+ Add a step…</option>
          {STEP_CHOICES.map((choice, index) => (
            <option key={choice.label} value={index} hidden={choice.label === "Sell all"}>
              {choice.label}
            </option>
          ))}
        </select>
        <button className="btn primary sm" type="submit" disabled={!name.trim() || !steps.length}>
          {fresh ? "Add" : "Save"}
        </button>
        {props.onDelete ? (
          <button type="button" className="btn ghost sm" onClick={props.onDelete}>
            Delete
          </button>
        ) : null}
      </div>
    </form>
  );
}
