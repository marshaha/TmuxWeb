#!/usr/bin/env node
// Stdio MCP server for the TmuxWeb iOS remote-debug
// interface. Zero dependencies: newline-delimited
// JSON-RPC 2.0 (initialize / tools/list / tools/call).
//
// Config (environment only, never commit the token):
//   TMUXWEB_IOS_DEBUG_HOST   device tailnet IP / *.ts.net
//   TMUXWEB_IOS_DEBUG_TOKEN  from Settings -> 远程调试
//   TMUXWEB_IOS_DEBUG_PORT   default 8765
import { createInterface } from "node:readline";
import { TOOLS, callTool, loadConfig } from "./lib.mjs";

let config;
try {
  config = loadConfig();
} catch (err) {
  console.error(`ios-debug-mcp: ${err.message}`);
  process.exit(2);
}

function send(message) {
  process.stdout.write(JSON.stringify(message) + "\n");
}

const rl = createInterface({ input: process.stdin });
rl.on("line", async (line) => {
  if (!line.trim()) return;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return;
  }
  const { id, method, params } = msg;
  if (id === undefined || id === null) return; // notification
  try {
    let result;
    if (method === "initialize") {
      result = {
        protocolVersion:
          params?.protocolVersion || "2024-11-05",
        capabilities: { tools: {} },
        serverInfo: {
          name: "tmuxweb-ios-debug",
          version: "0.164.0",
        },
      };
    } else if (method === "ping") {
      result = {};
    } else if (method === "tools/list") {
      result = {
        tools: TOOLS.map(({ name, description,
                             inputSchema }) =>
          ({ name, description, inputSchema })),
      };
    } else if (method === "tools/call") {
      try {
        result = await callTool(
          params?.name, params?.arguments || {}, config);
      } catch (err) {
        result = {
          isError: true,
          content: [{ type: "text", text: err.message }],
        };
      }
    } else {
      send({
        jsonrpc: "2.0", id,
        error: { code: -32601,
                 message: `method not found: ${method}` },
      });
      return;
    }
    send({ jsonrpc: "2.0", id, result });
  } catch (err) {
    send({
      jsonrpc: "2.0", id,
      error: { code: -32603, message: String(err.message) },
    });
  }
});
