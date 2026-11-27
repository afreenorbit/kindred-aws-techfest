// CloudFront Function (viewer request) for the static KindRed site in S3.
// - Old links redirect to where those pages live now (these were redirects in next.config.ts).
// - /case/<pair>, /families/<pair>, /patients/<id> and /swaps/<id> are served by one prebuilt page each ("_"), which
//   reads the id from the address bar.
// - Clean URLs: /pool is the file pool.html, / is index.html.
var REDIRECTS = {
  "/overview": "/pool", "/surgery": "/pool", "/medication": "/pool",
  "/family": "/case/P-0154", "/cypher": "/graph", "/exchanges": "/swaps"
};
var DYNAMIC = /^\/(case|families|patients|swaps)\/([^\/.]+)\/?$/;

function handler(event) {
  var req = event.request;
  var uri = req.uri;
  var trimmed = uri.length > 1 ? uri.replace(/\/+$/, "") : uri;
  if (REDIRECTS[trimmed]) {
    return { statusCode: 302, statusDescription: "Found", headers: { location: { value: REDIRECTS[trimmed] } } };
  }
  var m = trimmed.match(DYNAMIC);
  if (m) {
    req.uri = "/" + m[1] + "/_.html";
    return req;
  }
  if (trimmed === "/" || trimmed === "") {
    req.uri = "/index.html";
    return req;
  }
  var last = trimmed.split("/").pop();
  if (last.indexOf(".") === -1) {
    req.uri = trimmed + ".html";
  }
  return req;
}
