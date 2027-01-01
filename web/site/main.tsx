import { createRoot } from "react-dom/client";
import { Site } from "./Site";
import "../src/style.css";
import "./site.css";

createRoot(document.getElementById("root")!).render(<Site />);
