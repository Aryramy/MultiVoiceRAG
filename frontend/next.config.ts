import path from "node:path";
import type { NextConfig } from "next";

const api = process.env.VR_API_URL ?? "http://127.0.0.1:8000";

const config: NextConfig = {
  allowedDevOrigins: ["127.0.0.1"],
  turbopack: { root: path.resolve(__dirname) },
  // The browser only ever talks to this origin, so the session cookie stays first-party.
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${api}/api/:path*` }];
  },
  async redirects() {
    return [{ source: "/", destination: "/en", permanent: false }];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "Permissions-Policy", value: "microphone=(self), camera=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default config;
