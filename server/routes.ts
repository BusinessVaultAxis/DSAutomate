import type { Express } from "express";
import { createServer, type Server } from "http";
import proxy from "express-http-proxy";
import { spawn } from "child_process";
import path from "path";
import { fileURLToPath } from "url";

export async function registerRoutes(
  httpServer: Server,
  app: Express
): Promise<Server> {
  const __filename = fileURLToPath(import.meta.url);
  const __dirname = path.dirname(__filename);
  const projectRoot = path.resolve(__dirname, "..");

  // Start the Python Flask server
  console.log("Starting Python Backend on port 5001...");
  const pythonProcess = spawn("python3", ["app.py"], {
    cwd: projectRoot,
    stdio: "inherit",
  });

  pythonProcess.on("error", (err) => {
    console.error("Failed to start python process:", err);
  });

  // Proxy API requests to Flask
  app.use("/api", proxy("http://127.0.0.1:5001", {
    proxyReqPathResolver: (req) => {
      return "/api" + req.url;
    },
    timeout: 120000,
    proxyReqOptDecorator: (proxyReqOpts) => {
      proxyReqOpts.timeout = 120000;
      return proxyReqOpts;
    },
  }));

  const stopPython = () => {
    if (!pythonProcess.killed) {
      pythonProcess.kill();
    }
  };

  // Handle process termination to kill python process
  process.on("SIGTERM", stopPython);
  process.on("SIGINT", stopPython);
  process.on("exit", stopPython);

  return httpServer;
}
