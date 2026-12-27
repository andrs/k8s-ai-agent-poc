import { NextRequest, NextResponse } from "next/server";

function backendUrl(): string {
  return process.env.BACKEND_URL || "http://127.0.0.1:8000";
}

async function proxy(req: NextRequest, path: string[]): Promise<NextResponse> {
  // Browsers cannot send application/json to another site without a CORS preflight, which this
  // server never grants. Requiring it stops other websites from driving the agent.
  if (req.method === "POST" && !req.headers.get("content-type")?.startsWith("application/json")) {
    return NextResponse.json({ detail: "Content-Type must be application/json" }, { status: 415 });
  }
  const target = `${backendUrl()}/api/${path.map(encodeURIComponent).join("/")}${req.nextUrl.search}`;
  const init: RequestInit = {
    method: req.method,
    headers: { "Content-Type": "application/json" },
    cache: "no-store",
  };
  if (req.method !== "GET" && req.method !== "HEAD") {
    init.body = await req.text();
  }
  try {
    const res = await fetch(target, init);
    const body = await res.text();
    return new NextResponse(body, {
      status: res.status,
      headers: { "Content-Type": res.headers.get("content-type") || "application/json" },
    });
  } catch (err) {
    console.error(`backend unreachable at ${backendUrl()}:`, err);
    return NextResponse.json({ detail: "The backend is not reachable. Is its pod running?" }, { status: 502 });
  }
}

type RouteParams = { params: Promise<{ path: string[] }> };

export async function GET(req: NextRequest, { params }: RouteParams) {
  return proxy(req, (await params).path);
}

export async function POST(req: NextRequest, { params }: RouteParams) {
  return proxy(req, (await params).path);
}
