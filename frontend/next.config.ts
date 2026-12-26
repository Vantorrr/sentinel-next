import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  reactStrictMode: true,
  devIndicators: false,
  turbopack: { root: process.cwd() },
  poweredByHeader: false,
};

export default nextConfig;
