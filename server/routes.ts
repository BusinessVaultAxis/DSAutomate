import type { Express } from "express";
import { createServer, type Server } from "http";
import proxy from "express-http-proxy";
import { spawn } from "child_process";

export async function registerRoutes(
  httpServer: Server,
  app: Express
): Promise<Server> {
  // Start the Python Flask server
  console.log("Starting Python Backend on port 5001...");
  const pythonProcess = spawn("python3", ["app.py"], { stdio: "inherit" });

  pythonProcess.on("error", (err) => {
    console.error("Failed to start python process:", err);
  });

  // Proxy API requests to Flask
  app.use("/api", proxy("http://127.0.0.1:5001", {
    proxyReqPathResolver: (req) => {
      return "/api" + req.url;
    }
  }));

  // Handle process termination to kill python process
  process.on('SIGTERM', () => {
    pythonProcess.kill();
  });

  return httpServer;
}
