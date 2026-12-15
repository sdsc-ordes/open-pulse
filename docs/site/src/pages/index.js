import React from "react";
import Head from "@docusaurus/Head";
import { Redirect } from "@docusaurus/router";
import useBaseUrl from "@docusaurus/useBaseUrl";

// The docs root has no page of its own: send visitors to the general docs.
// The meta refresh covers visitors without JavaScript.
export default function DocsRoot() {
  const target = useBaseUrl("/general/");
  return (
    <>
      <Head>
        <meta httpEquiv="refresh" content={`0; url=${target}`} />
      </Head>
      <Redirect to={target} />
    </>
  );
}
