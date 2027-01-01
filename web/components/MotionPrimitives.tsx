"use client";

import { motion, useScroll, useSpring } from "motion/react";
import type { ReactNode, RefObject } from "react";

const FAST_EASE = [0.22, 1, 0.36, 1] as const;

export function PageTransition({
  children,
  routeKey,
}: {
  children: ReactNode;
  routeKey: string;
}) {
  return (
    <motion.div
      key={routeKey}
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.22, ease: FAST_EASE }}
      className="h-full"
    >
      {children}
    </motion.div>
  );
}

export function ScrollProgressBar({
  containerRef,
}: {
  containerRef: RefObject<HTMLElement | null>;
}) {
  const { scrollYProgress } = useScroll({ container: containerRef });
  const scaleX = useSpring(scrollYProgress, {
    stiffness: 240,
    damping: 32,
    restDelta: 0.001,
  });

  return (
    <motion.div
      style={{ scaleX, transformOrigin: "0% 50%" }}
      className="h-[2px] w-full bg-gradient-to-r from-[#38BDF8] via-[#818CF8] to-[#10B981] opacity-85"
    />
  );
}

export function RevealSection({
  children,
  delay = 0,
  className = "",
}: {
  children: ReactNode;
  delay?: number;
  className?: string;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 14 }}
      whileInView={{ opacity: 1, y: 0 }}
      viewport={{ once: true, amount: "some" }}
      transition={{ duration: 0.28, delay, ease: FAST_EASE }}
      className={className}
    >
      {children}
    </motion.div>
  );
}

export function MotionCard({
  children,
  delay = 0,
  className = "",
}: {
  children: ReactNode;
  delay?: number;
  className?: string;
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 12, scale: 0.99 }}
      whileInView={{ opacity: 1, y: 0, scale: 1 }}
      viewport={{ once: true, amount: "some" }}
      whileHover={{ y: -2, transition: { duration: 0.14 } }}
      transition={{ duration: 0.24, delay, ease: FAST_EASE }}
      className={className}
    >
      {children}
    </motion.div>
  );
}

export function ActiveTabPill({ layoutId }: { layoutId: string }) {
  return (
    <motion.span
      layoutId={layoutId}
      transition={{ type: "spring", stiffness: 420, damping: 32 }}
      className="absolute inset-0 -z-10 rounded-[8px] bg-[#38BDF8]"
    />
  );
}
