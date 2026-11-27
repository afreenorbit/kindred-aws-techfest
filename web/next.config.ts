import type { NextConfig } from "next";

// A static site: `next build` writes plain files to out/, which deploy/aws/deploy.sh uploads to S3 behind CloudFront.
// The old-link redirects and the one-page-per-route mapping for /case, /families, /patients and /swaps live in the
// CloudFront Function deploy/aws/cloudfront-router.js.
const nextConfig: NextConfig = {
  output: "export",
  images: { unoptimized: true },
  // Keep the Next.js dev badge out of screen recordings.
  devIndicators: false,
};

export default nextConfig;
