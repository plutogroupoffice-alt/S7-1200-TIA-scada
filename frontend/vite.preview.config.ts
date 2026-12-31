// Temporary Arena live-preview config: allows the sandbox preview host.
// Not part of the shipped build; delete after previewing.
import { defineConfig, mergeConfig } from "vite";
import base from "./vite.config";

export default mergeConfig(
  base,
  defineConfig({
    server: { allowedHosts: true },
  })
);
