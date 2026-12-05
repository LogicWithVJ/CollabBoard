import React, { useState } from "react";

const USER_COLORS = [
  "#7c3aed",
  "#2563eb",
  "#0d9488",
  "#ec4899",
  "#f59e0b",
  "#ef4444",
];

interface LobbyModalProps {
  defaultRoom: string;
  defaultName: string;
  onJoin: (roomId: string, userName: string, color: string) => void;
}

export const LobbyModal: React.FC<LobbyModalProps> = ({
  defaultRoom,
  defaultName,
  onJoin,
}) => {
  const [roomId, setRoomId] = useState(defaultRoom);
  const [userName, setUserName] = useState(defaultName);
  const [color, setColor] = useState(
    USER_COLORS[Math.floor(Math.random() * USER_COLORS.length)]
  );

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const cleanRoom = roomId.trim().replace(/\s+/g, "-").toLowerCase() || "my-board";
    const cleanName = userName.trim() || "Guest";
    onJoin(cleanRoom, cleanName, color);
  };

  return (
    <div className="lobby-backdrop">
      <form className="lobby-card" onSubmit={submit}>
        <div style={{ display: "flex", alignItems: "center", gap: 11, marginBottom: 6 }}>
          <div className="brand-badge">CB</div>
          <div>
            <h1 style={{ margin: 0, fontSize: 21, color: "#0f172a" }}>CollabBoard</h1>
            <p style={{ margin: 0, fontSize: 13, color: "#64748b" }}>
              Sketch ideas and write code together in real time
            </p>
          </div>
        </div>

        <div style={{ marginTop: 22, marginBottom: 14 }}>
          <label className="field-label">Board name</label>
          <input
            className="text-input"
            value={roomId}
            onChange={(e) => setRoomId(e.target.value)}
            placeholder="e.g. design-sprint"
          />
          <div style={{ display: "flex", gap: 6, marginTop: 8, flexWrap: "wrap" }}>
            {["design-sprint", "brainstorm", "team-notes"].map((preset) => (
              <button
                key={preset}
                type="button"
                className="preset-chip"
                onClick={() => setRoomId(preset)}
              >
                {preset}
              </button>
            ))}
          </div>
        </div>

        <div style={{ marginBottom: 16 }}>
          <label className="field-label">Your name</label>
          <input
            className="text-input"
            value={userName}
            onChange={(e) => setUserName(e.target.value)}
            placeholder="e.g. Alex"
          />
        </div>

        <div style={{ marginBottom: 22 }}>
          <label className="field-label">Your color</label>
          <div style={{ display: "flex", gap: 8 }}>
            {USER_COLORS.map((c) => (
              <button
                key={c}
                type="button"
                className={`color-swatch ${color === c ? "active" : ""}`}
                style={{ backgroundColor: c, width: 24, height: 24 }}
                onClick={() => setColor(c)}
              />
            ))}
          </div>
        </div>

        <button className="primary-btn" type="submit">
          Open Board
        </button>
      </form>
    </div>
  );
};
