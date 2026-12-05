export type ElementKind =
  | "pen"
  | "line"
  | "arrow"
  | "rect"
  | "ellipse"
  | "text"
  | "sticky";

export type ViewMode = "split" | "board" | "code";

export type BoardTool =
  | "select"
  | "pen"
  | "line"
  | "arrow"
  | "rect"
  | "ellipse"
  | "sticky"
  | "text"
  | "eraser";

export interface Point {
  x: number;
  y: number;
}

export interface WhiteboardElement {
  id: string;
  kind: ElementKind;
  x: number;
  y: number;
  width: number;
  height: number;
  points: Point[];
  stroke: string;
  fill: string;
  stroke_width: number;
  text: string;
  font_size: number;
  lamport_ts: number;
  updated_by: string;
  deleted: boolean;
  version: number;
}

export interface CursorState {
  client_id: string;
  user_name: string;
  color: string;
  instance_id: string;
  board_x: number | null;
  board_y: number | null;
  active_tool: string | null;
  code_pos: number | null;
  code_selection_end: number | null;
  active_view: ViewMode;
  last_seen: number;
}

export interface TextSplice {
  pos: number;
  delete_count: number;
  insert_text: string;
}

export type OTComponent = number | string;

export interface PdfAttachment {
  file_id: string;
  filename: string;
  url: string;
  uploaded_by: string;
  lamport_ts: number;
}

export interface SyncEventLog {
  id: string;
  timestamp: string;
  kind: "ot" | "crdt" | "pubsub" | "presence" | "conflict";
  summary: string;
  detail?: string;
}
