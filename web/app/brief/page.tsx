"use client";

import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, HelpCircle, ArrowUpRight } from "lucide-react";
import { useRouter } from "next/navigation";

import { useChatContext } from "../chat-context";
import { MotionCard, RevealSection } from "@/components/MotionPrimitives";
import { MarkdownView } from "@/components/MarkdownView";
import { nexusFetch } from "@/lib/api";

interface BriefingResponse {
  briefing: {
    content: { report_markdown?: string };
    created_at: string | null;
  } | null;
  disputed_claims: Array<{ id: string; statement: string }>;
  open_questions: Array<{ id: string; question_text: string }>;
}

export default function DailyBriefPage() {
  const router = useRouter();
  const { startNewChat, setPendingQuestion } = useChatContext();
  const { data, isLoading } = useQuery({
    queryKey: ["briefings", "latest"],
    queryFn: () => nexusFetch<BriefingResponse>("/api/v1/briefings/latest"),
  });

  const updatedLabel = data?.briefing?.created_at
    ? new Date(data.briefing.created_at).toLocaleString()
    : null;

  async function investigateQuestion(q: string) {
    await startNewChat();
    setPendingQuestion(q);
    router.push("/");
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="font-[family-name:var(--font-jakarta)] text-[24px] font-semibold tracking-[-0.02em] text-[#F1F5F9]">
            Daily Brief
          </h1>
          <p className="text-[14px] text-[#94A3B8]">
            Curated AI &amp; engineering briefing synthesized from monitored sources.
          </p>
        </div>
        {updatedLabel && (
          <span className="font-[family-name:var(--font-jetbrains)] text-[12px] text-[#94A3B8]">
            Updated {updatedLabel}
          </span>
        )}
      </div>

      {isLoading && (
        <div className="rounded-[12px] border border-[#1F2636] bg-[#121621] p-6 text-sm text-[#94A3B8]">
          Loading latest brief...
        </div>
      )}

      <RevealSection className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <section className="lg:col-span-2 rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-6">
          {data?.briefing?.content?.report_markdown ? (
            <MarkdownView content={data.briefing.content.report_markdown} />
          ) : (
            <p className="text-[14px] text-[#94A3B8]">No Daily Brief yet.</p>
          )}
        </section>

        <div className="space-y-4">
          <MotionCard className="rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-5">
            <h2 className="flex items-center gap-2 font-[family-name:var(--font-jakarta)] text-[15px] font-semibold text-[#F59E0B] mb-3">
              <AlertTriangle className="h-4 w-4" />
              Conflicting Reports
            </h2>
            <div className="space-y-2.5">
              {data?.disputed_claims?.length ? (
                data.disputed_claims.map((c) => (
                  <div
                    key={c.id}
                    className="rounded-[10px] border border-[#F59E0B]/25 bg-[#472A00]/30 p-3 text-[13px] text-[#FFDDB8] leading-relaxed"
                  >
                    {c.statement}
                  </div>
                ))
              ) : (
                <p className="text-[13px] text-[#94A3B8]">Nothing conflicting right now.</p>
              )}
            </div>
          </MotionCard>

          <MotionCard delay={0.05} className="rounded-[12px] border border-[#1F2636] bg-[#121621]/85 backdrop-blur-sm p-5">
            <h2 className="flex items-center gap-2 font-[family-name:var(--font-jakarta)] text-[15px] font-semibold text-[#38BDF8] mb-3">
              <HelpCircle className="h-4 w-4" />
              Open Questions
            </h2>
            <div className="space-y-2">
              {data?.open_questions?.length ? (
                data.open_questions.map((q) => (
                  <button
                    key={q.id}
                    type="button"
                    onClick={() => void investigateQuestion(q.question_text)}
                    className="w-full text-left group flex items-start justify-between gap-2 rounded-[10px] border border-[#1F2636] bg-[#0D1017] p-3 text-[13px] text-[#F1F5F9] hover:border-[#38BDF8]/60 hover:bg-[#171D2B] transition-colors"
                  >
                    <span>{q.question_text}</span>
                    <ArrowUpRight className="h-3.5 w-3.5 shrink-0 text-[#94A3B8] group-hover:text-[#38BDF8] mt-0.5" />
                  </button>
                ))
              ) : (
                <p className="text-[13px] text-[#94A3B8]">No open questions right now.</p>
              )}
            </div>
          </MotionCard>
        </div>
      </RevealSection>
    </div>
  );
}
