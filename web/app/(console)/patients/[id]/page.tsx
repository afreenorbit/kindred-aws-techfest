import View from "./View";

// A static export (S3 + CloudFront) builds one page for every id; the id itself is read from the URL in the browser.
export function generateStaticParams() {
  return [{ id: "_" }];
}

export default function Page() {
  return <View />;
}
