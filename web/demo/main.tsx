import { createRoot } from "react-dom/client";
import "../src/style.css";
import { Demo } from "./Demo";
import "./demo.css";

createRoot(document.getElementById("root")!).render(<Demo />);
