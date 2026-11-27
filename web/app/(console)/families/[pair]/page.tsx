import View from "./View";

// A static export (S3 + CloudFront) builds one page for every pair; the pair itself is read from the URL in the browser.
export function generateStaticParams() {
  return [{ pair: "_" }];
}

export default function Page() {
  return <View />;
}
