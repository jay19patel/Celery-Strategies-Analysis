"use client";

import { useParams } from "next/navigation";

import { PositionDetail } from "@/components/positions/position-detail";

export default function PositionPage() {
  const { id } = useParams<{ id: string }>();
  return <PositionDetail id={decodeURIComponent(id)} />;
}
