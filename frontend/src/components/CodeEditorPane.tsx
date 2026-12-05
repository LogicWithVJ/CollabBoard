import React, { useEffect, useImperativeHandle, useRef } from "react";
import { Annotation, Compartment, EditorState, StateEffect, StateField } from "@codemirror/state";
import {
  Decoration,
  type DecorationSet,
  EditorView,
  WidgetType,
  drawSelection,
  highlightActiveLine,
  keymap,
  lineNumbers,
} from "@codemirror/view";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { bracketMatching, defaultHighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { python } from "@codemirror/lang-python";
import { javascript } from "@codemirror/lang-javascript";
import { json } from "@codemirror/lang-json";
import { markdown } from "@codemirror/lang-markdown";
import type { CursorState, TextSplice } from "../types";
import { OTOp } from "../sync/otClient";

export const REMOTE_TX = Annotation.define<boolean>();

const cleanLightTheme = EditorView.theme({
  "&": {
    backgroundColor: "#ffffff",
    color: "#0f172a",
  },
  ".cm-gutters": {
    backgroundColor: "#f8fafc",
    color: "#94a3b8",
    borderRight: "1px solid #e2e8f0",
  },
  ".cm-activeLine": {
    backgroundColor: "#f8fafc",
  },
  ".cm-activeLineGutter": {
    backgroundColor: "#f1f5f9",
    color: "#475569",
  },
});

class RemoteCursorWidget extends WidgetType {
  constructor(readonly name: string, readonly color: string) {
    super();
  }
  eq(other: RemoteCursorWidget): boolean {
    return other.name === this.name && other.color === this.color;
  }
  toDOM(): HTMLElement {
    const span = document.createElement("span");
    span.className = "cm-remote-cursor";
    span.style.setProperty("--cursor-color", this.color);
    const label = document.createElement("span");
    label.className = "cm-remote-label";
    label.textContent = this.name;
    span.appendChild(label);
    return span;
  }
}

const setRemoteCursorsEffect = StateEffect.define<CursorState[]>();

const remoteCursorField = StateField.define<DecorationSet>({
  create: () => Decoration.none,
  update(decos, tr) {
    let updated = decos.map(tr.changes);
    for (const eff of tr.effects) {
      if (eff.is(setRemoteCursorsEffect)) {
        const docLen = tr.state.doc.length;
        const widgets: Array<ReturnType<Decoration["range"]>> = [];
        for (const c of eff.value) {
          if (c.code_pos === null || c.code_pos === undefined) continue;
          const pos = Math.max(0, Math.min(docLen, c.code_pos));
          widgets.push(
            Decoration.widget({
              widget: new RemoteCursorWidget(c.user_name, c.color),
              side: 1,
            }).range(pos)
          );
        }
        widgets.sort((a, b) => a.from - b.from);
        updated = Decoration.set(widgets, true);
      }
    }
    return updated;
  },
  provide: (f) => EditorView.decorations.from(f),
});

function getLanguageExtension(lang: string) {
  switch (lang) {
    case "javascript":
      return javascript();
    case "typescript":
      return javascript({ typescript: true, jsx: true });
    case "json":
      return json();
    case "markdown":
      return markdown();
    case "python":
    default:
      return python();
  }
}

export interface CodeEditorHandle {
  resetDocument: (text: string) => void;
  applyRemoteOp: (op: OTOp) => void;
}

interface CodeEditorPaneProps {
  initialText: string;
  language: string;
  cursors: CursorState[];
  myClientId: string;
  onLocalOp: (op: OTOp) => void;
  onCaretMove: (pos: number, selEnd: number) => void;
  onLanguageChange: (lang: string) => void;
}

export const CodeEditorPane = React.forwardRef<CodeEditorHandle, CodeEditorPaneProps>(
  (
    {
      initialText,
      language,
      cursors,
      myClientId,
      onLocalOp,
      onCaretMove,
      onLanguageChange,
    },
    ref
  ) => {
    const hostRef = useRef<HTMLDivElement | null>(null);
    const viewRef = useRef<EditorView | null>(null);
    const langCompartmentRef = useRef(new Compartment());

    const onLocalOpRef = useRef(onLocalOp);
    const onCaretMoveRef = useRef(onCaretMove);
    onLocalOpRef.current = onLocalOp;
    onCaretMoveRef.current = onCaretMove;

    useEffect(() => {
      if (!hostRef.current) return;

      const state = EditorState.create({
        doc: initialText,
        extensions: [
          lineNumbers(),
          highlightActiveLine(),
          drawSelection(),
          history(),
          bracketMatching(),
          syntaxHighlighting(defaultHighlightStyle, { fallback: true }),
          cleanLightTheme,
          langCompartmentRef.current.of(getLanguageExtension(language)),
          remoteCursorField,
          keymap.of([...defaultKeymap, ...historyKeymap]),
          EditorView.updateListener.of((update) => {
            const isRemote = update.transactions.some((tr) => tr.annotation(REMOTE_TX));
            if (update.docChanged && !isRemote) {
              const splices: TextSplice[] = [];
              const baseLen = update.startState.doc.length;
              update.changes.iterChanges((fromA, toA, _fromB, _toB, inserted) => {
                splices.push({
                  pos: fromA,
                  delete_count: toA - fromA,
                  insert_text: inserted.toString(),
                });
              });
              if (splices.length > 0) {
                const op = OTOp.fromSplices(baseLen, splices);
                onLocalOpRef.current(op);
              }
            }
            if (update.selectionSet && !isRemote) {
              const sel = update.state.selection.main;
              onCaretMoveRef.current(sel.head, sel.anchor);
            }
          }),
        ],
      });

      const view = new EditorView({ state, parent: hostRef.current });
      viewRef.current = view;

      return () => {
        view.destroy();
        viewRef.current = null;
      };
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useEffect(() => {
      const view = viewRef.current;
      if (!view) return;
      view.dispatch({
        effects: langCompartmentRef.current.reconfigure(getLanguageExtension(language)),
      });
    }, [language]);

    useEffect(() => {
      const view = viewRef.current;
      if (!view) return;
      const remotes = cursors.filter((c) => c.client_id !== myClientId);
      view.dispatch({
        effects: setRemoteCursorsEffect.of(remotes),
        annotations: REMOTE_TX.of(true),
      });
    }, [cursors, myClientId]);

    useImperativeHandle(ref, () => ({
      resetDocument(text: string) {
        const view = viewRef.current;
        if (!view) return;
        const curHead = view.state.selection.main.head;
        const clamped = Math.min(curHead, text.length);
        view.dispatch({
          changes: { from: 0, to: view.state.doc.length, insert: text },
          selection: { anchor: clamped },
          annotations: REMOTE_TX.of(true),
        });
      },
      applyRemoteOp(op: OTOp) {
        const view = viewRef.current;
        if (!view) return;
        const changes = op.toBaseChanges();
        if (changes.length === 0) return;
        view.dispatch({
          changes,
          annotations: REMOTE_TX.of(true),
        });
      },
    }));

    return (
      <div className="code-pane">
        <div className="code-header">
          <span style={{ fontWeight: 600, color: "#0f172a" }}>Notes & Code</span>
          <select
            className="code-select"
            value={language}
            onChange={(e) => onLanguageChange(e.target.value)}
          >
            <option value="python">Python</option>
            <option value="typescript">TypeScript</option>
            <option value="javascript">JavaScript</option>
            <option value="json">JSON</option>
            <option value="markdown">Markdown</option>
          </select>
        </div>
        <div ref={hostRef} className="code-editor-host" />
      </div>
    );
  }
);

CodeEditorPane.displayName = "CodeEditorPane";
