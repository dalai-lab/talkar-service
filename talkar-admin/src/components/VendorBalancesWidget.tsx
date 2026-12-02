"use client";

import React, { useEffect, useState } from "react";
import { adminFetch } from "@/lib/api";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Phone,
  Mic,
  Volume2,
  Zap,
  Brain,
  Languages,
  RefreshCw,
  ExternalLink,
  ShieldAlert,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  HelpCircle,
  FlaskConical,
  RotateCcw,
  PowerOff,
} from "lucide-react";

interface VendorData {
  vendor: string;
  display_name: string;
  balance: number | null;
  units: string;
  quota_limit?: number | null;
  status: "healthy" | "warning" | "critical" | "payg_active" | "not_configured" | "error";
  auto_recharge?: boolean;
  overages_enabled?: boolean;
  next_reset_at?: string | null;
  error_message?: string | null;
  console_url: string;
  warning_threshold: number;
  critical_threshold: number;
  checked_at?: string;
  test_override?: boolean;
  test_override_expires_at?: string | null;
}

interface SafetyStatusData {
  is_shutdown: boolean;
  mode: string;
  floor_usd: number;
  triggered_by_vendor?: string | null;
  triggered_balance_usd?: number | null;
  reason?: string | null;
  block_new_calls: boolean;
  test_override_vendor?: string | null;
  test_override_balance_usd?: number | null;
  test_override_expires_at?: string | null;
  test_override_seconds_remaining?: number | null;
  paused_campaign_ids: number[];
  running_campaigns: number;
  active_calls: number;
}

interface VendorBalancesResponse {
  updated_at: string;
  overall_healthy: boolean;
  vendors: Record<string, VendorData>;
}

export function VendorBalancesWidget() {
  const [data, setData] = useState<VendorBalancesResponse | null>(null);
  const [safetyStatus, setSafetyStatus] = useState<SafetyStatusData | null>(null);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // $1 Safety Test modal state
  const [testModalOpen, setTestModalOpen] = useState(false);
  const [testVendor, setTestVendor] = useState("smallest");
  const [testBalanceUsd, setTestBalanceUsd] = useState("0.99");
  const [testTtlMinutes, setTestTtlMinutes] = useState("10");
  const [testPauseCampaigns, setTestPauseCampaigns] = useState(true);
  const [testBlockCalls, setTestBlockCalls] = useState(true);
  const [testSubmitting, setTestSubmitting] = useState(false);
  const [clearingSafety, setClearingSafety] = useState(false);
  const [resumePausedOnClear, setResumePausedOnClear] = useState(true);

  // Manual Maintenance ("Down Talkar") modal state
  const [maintModalOpen, setMaintModalOpen] = useState(false);
  const [maintReason, setMaintReason] = useState("Scheduled platform maintenance");
  const [maintPauseCampaigns, setMaintPauseCampaigns] = useState(true);
  const [maintSubmitting, setMaintSubmitting] = useState(false);

  const fetchBalances = async () => {
    try {
      const [balRes, safetyRes] = await Promise.all([
        adminFetch("/admin/vendor-balances"),
        adminFetch("/admin/vendor-balances/safety-status"),
      ]);
      if (balRes.ok) {
        const json = await balRes.json();
        setData(json);
        setError(null);
      } else {
        setError("Unable to load vendor balances");
      }
      if (safetyRes.ok) {
        setSafetyStatus(await safetyRes.json());
      }
    } catch (e: any) {
      setError(e.message || "Failed to fetch balances");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchBalances();
  }, []);

  useEffect(() => {
    if (!safetyStatus?.is_shutdown || !safetyStatus?.test_override_seconds_remaining) {
      return;
    }
    const timer = setInterval(() => {
      setSafetyStatus((prev) => {
        if (!prev || prev.test_override_seconds_remaining === null || prev.test_override_seconds_remaining === undefined) {
          return prev;
        }
        const next = Math.max(0, prev.test_override_seconds_remaining - 1);
        if (next === 0) {
          fetchBalances();
        }
        return { ...prev, test_override_seconds_remaining: next };
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [safetyStatus?.is_shutdown, safetyStatus?.mode]);

  const handleSync = async () => {
    setSyncing(true);
    try {
      const res = await adminFetch("/admin/vendor-balances/refresh", { method: "POST" });
      if (res.ok) {
        const json = await res.json();
        setData(json);
        setError(null);
      }
      const safetyRes = await adminFetch("/admin/vendor-balances/safety-status");
      if (safetyRes.ok) {
        setSafetyStatus(await safetyRes.json());
      }
    } catch (e) {
      console.error("Sync failed", e);
    } finally {
      setSyncing(false);
    }
  };

  const handleRunSafetyTest = async () => {
    setTestSubmitting(true);
    try {
      const res = await adminFetch("/admin/vendor-balances/safety-test/override", {
        method: "POST",
        body: JSON.stringify({
          vendor: testVendor,
          simulated_balance_usd: Number(testBalanceUsd) || 0.99,
          ttl_minutes: Number(testTtlMinutes) || 10,
          pause_campaigns: testPauseCampaigns,
          block_new_calls: testBlockCalls,
          notify_admins: false,
        }),
      });
      if (res.ok) {
        setTestModalOpen(false);
        await fetchBalances();
      } else {
        setError("Failed to trigger $1 safety override test");
      }
    } catch (e: any) {
      setError(e.message || "Safety override test failed");
    } finally {
      setTestSubmitting(false);
    }
  };

  const handleEnableMaintenance = async () => {
    setMaintSubmitting(true);
    try {
      const res = await adminFetch("/admin/vendor-balances/maintenance", {
        method: "POST",
        body: JSON.stringify({
          enable: true,
          reason: maintReason.trim() || "Scheduled platform maintenance",
          pause_campaigns: maintPauseCampaigns,
        }),
      });
      if (res.ok) {
        setMaintModalOpen(false);
        setError(null);
        await fetchBalances();
      } else {
        setError("Failed to enable maintenance mode");
      }
    } catch (e: any) {
      setError(e.message || "Failed to enable maintenance mode");
    } finally {
      setMaintSubmitting(false);
    }
  };

  const handleClearSafety = async (forceBypass = false) => {
    setClearingSafety(true);
    try {
      const res = await adminFetch("/admin/vendor-balances/safety-test/clear", {
        method: "POST",
        body: JSON.stringify({
          resume_paused_campaigns: resumePausedOnClear,
          force_bypass: forceBypass,
        }),
      });
      if (res.ok) {
        setError(null);
        await fetchBalances();
      } else {
        const errJson = await res.json().catch(() => ({}));
        setError(errJson?.detail?.message || "Cannot clear shutdown while a real vendor is below $1.00");
      }
    } catch (e: any) {
      setError(e.message || "Failed to clear safety shutdown");
    } finally {
      setClearingSafety(false);
    }
  };

  const getStatusBadge = (status: string, isTestOverride?: boolean) => {
    if (isTestOverride) {
      return (
        <Badge className="bg-purple-50 text-purple-700 border-purple-200 font-bold flex items-center gap-1">
          <FlaskConical className="w-3 h-3 text-purple-600" /> TEST OVERRIDE
        </Badge>
      );
    }
    switch (status) {
      case "healthy":
        return (
          <Badge className="bg-emerald-50 text-emerald-700 border-emerald-200 font-medium flex items-center gap-1">
            <CheckCircle2 className="w-3 h-3 text-emerald-600" /> Healthy
          </Badge>
        );
      case "payg_active":
        return (
          <Badge className="bg-blue-50 text-blue-700 border-blue-200 font-medium flex items-center gap-1">
            <CheckCircle2 className="w-3 h-3 text-blue-600" /> Pay-As-You-Go
          </Badge>
        );
      case "warning":
        return (
          <Badge className="bg-amber-50 text-amber-700 border-amber-200 font-medium flex items-center gap-1 animate-pulse">
            <AlertTriangle className="w-3 h-3 text-amber-600" /> Low Balance
          </Badge>
        );
      case "critical":
        return (
          <Badge className="bg-red-50 text-red-700 border-red-200 font-bold flex items-center gap-1 animate-pulse">
            <XCircle className="w-3 h-3 text-red-600" /> Critical / Empty
          </Badge>
        );
      case "not_configured":
        return (
          <Badge className="bg-slate-100 text-slate-500 border-slate-200 font-medium flex items-center gap-1">
            <HelpCircle className="w-3 h-3" /> Not Configured
          </Badge>
        );
      default:
        return (
          <Badge className="bg-slate-100 text-slate-600 border-slate-200 font-medium flex items-center gap-1">
            <AlertTriangle className="w-3 h-3 text-slate-400" /> Check Needed
          </Badge>
        );
    }
  };

  const vendors = data?.vendors || {};
  const plivo = vendors["plivo"];
  const deepgram = vendors["deepgram"];
  const elevenlabs = vendors["elevenlabs"];
  const smallest = vendors["smallest"];
  const openai = vendors["openai"];
  const sarvam = vendors["sarvam"];

  const formatRelativeTime = (isoString?: string) => {
    if (!isoString) return "Never";
    try {
      const diffSec = Math.floor((new Date().getTime() - new Date(isoString).getTime()) / 1000);
      if (diffSec < 60) return "Just now";
      if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
      return `${Math.floor(diffSec / 3600)}h ago`;
    } catch {
      return "Recently";
    }
  };

  return (
    <div className="space-y-4">
      {/* Header Bar */}
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-3 bg-white p-4 rounded-xl border border-slate-200/80 shadow-none">
        <div>
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-[#fe6905]" />
            <h2 className="text-sm font-semibold text-slate-900">
              Upstream Infrastructure & Vendor Balances
            </h2>
            {data && (
              <span className="text-[11px] px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 font-medium">
                Last checked {formatRelativeTime(data.updated_at)}
              </span>
            )}
          </div>
          <p className="text-xs text-slate-500 mt-1">
            Live credit pools for telecom and voice AI. Priority alerts automatically dispatch to{" "}
            <span className="font-mono text-slate-700 font-medium">it@4thorbit.com</span>.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            onClick={() => setMaintModalOpen(true)}
            disabled={loading || safetyStatus?.is_shutdown}
            className="h-8 text-xs border-red-200 bg-red-50/60 text-red-700 hover:bg-red-100 font-medium flex items-center gap-1.5"
          >
            <PowerOff className="w-3.5 h-3.5 text-red-600" />
            Maintenance Mode
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={() => setTestModalOpen(true)}
            disabled={loading}
            className="h-8 text-xs border-amber-200 bg-amber-50/50 text-amber-800 hover:bg-amber-100 font-medium flex items-center gap-1.5"
          >
            <FlaskConical className="w-3.5 h-3.5 text-amber-600" />
            Test $1 Safety Stop
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={handleSync}
            disabled={syncing || loading}
            className="h-8 text-xs border-slate-200 hover:bg-slate-50 font-medium flex items-center gap-1.5"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin text-[#fe6905]" : "text-slate-500"}`} />
            {syncing ? "Checking Live..." : "Sync Now"}
          </Button>
        </div>
      </div>

      {/* Global $1.00 Platform Safety Status Banner */}
      {safetyStatus && (
        <div
          className={`p-3 rounded-xl border text-xs flex flex-col sm:flex-row sm:items-center justify-between gap-3 ${
            safetyStatus.is_shutdown
              ? "bg-red-50 border-red-200 text-red-900"
              : "bg-emerald-50/60 border-emerald-200/80 text-emerald-900"
          }`}
        >
          <div className="flex items-start sm:items-center gap-2">
            {safetyStatus.is_shutdown ? (
              <XCircle className="w-4 h-4 text-red-600 flex-shrink-0 mt-0.5 sm:mt-0" />
            ) : (
              <CheckCircle2 className="w-4 h-4 text-emerald-600 flex-shrink-0 mt-0.5 sm:mt-0" />
            )}
            <div>
              <span className="font-semibold">
                {safetyStatus.is_shutdown
                  ? `PLATFORM SAFETY SHUTDOWN ACTIVE (${safetyStatus.mode})`
                  : `Platform Safety Guard: Active ($${safetyStatus.floor_usd.toFixed(2)} USD floor)`}
              </span>
              <span className="ml-2 text-[11px] opacity-80">
                Running Campaigns: {safetyStatus.running_campaigns} · Active Live Calls: {safetyStatus.active_calls}
              </span>
              {safetyStatus.is_shutdown && safetyStatus.reason && (
                <div className="text-[11px] mt-0.5 text-red-700">
                  {safetyStatus.reason}
                  {safetyStatus.paused_campaign_ids.length > 0 &&
                    ` · Paused ${safetyStatus.paused_campaign_ids.length} campaign(s)`}
                  {safetyStatus.test_override_seconds_remaining !== null &&
                    safetyStatus.test_override_seconds_remaining !== undefined &&
                    ` · Auto-expires in ${Math.floor(safetyStatus.test_override_seconds_remaining / 60)}m ${
                      safetyStatus.test_override_seconds_remaining % 60
                    }s`}
                </div>
              )}
            </div>
          </div>

          {safetyStatus.is_shutdown && (
            <div className="flex items-center gap-3 flex-shrink-0">
              {safetyStatus.paused_campaign_ids.length > 0 && (
                <label className="flex items-center gap-1.5 text-[11px] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={resumePausedOnClear}
                    onChange={(e) => setResumePausedOnClear(e.target.checked)}
                    className="rounded border-red-300"
                  />
                  Resume {safetyStatus.paused_campaign_ids.length} paused
                </label>
              )}
              <Button
                size="sm"
                variant="outline"
                onClick={() => handleClearSafety(false)}
                disabled={clearingSafety}
                className="h-7 text-xs bg-white border-red-300 text-red-800 hover:bg-red-100 flex items-center gap-1"
              >
                <RotateCcw className="w-3 h-3" />
                {clearingSafety ? "Restoring..." : "Clear & Restore"}
              </Button>
            </div>
          )}
        </div>
      )}

      {error && (
        <div className="p-3 rounded-lg bg-amber-50 border border-amber-200 text-amber-800 text-xs flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 text-amber-600 flex-shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Bento Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-6 gap-4">
        {/* 1. Plivo */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none flex flex-col justify-between">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <div className="flex items-center gap-2">
              <div className="p-1.5 rounded-lg bg-blue-50 text-blue-600 border border-blue-100">
                <Phone className="h-4 w-4" />
              </div>
              <div>
                <CardTitle className="text-xs font-semibold text-slate-900">Plivo Telephony</CardTitle>
                <p className="text-[10px] text-slate-400">Carrier Trunking</p>
              </div>
            </div>
            {getStatusBadge(plivo?.status || "not_configured", plivo?.test_override)}
          </CardHeader>
          <CardContent className="px-4 pb-4 pt-1 space-y-3">
            <div>
              <div className="text-2xl font-bold font-mono text-slate-900 tracking-tight flex items-baseline gap-1.5 flex-wrap">
                <span>
                  {plivo?.balance !== null && plivo?.balance !== undefined
                    ? `${plivo.units === "INR" ? "₹" : "$"}${plivo.balance.toFixed(2)}`
                    : plivo?.status === "not_configured"
                    ? "Not Configured"
                    : "—"}
                </span>
                {plivo?.balance !== null && plivo?.balance !== undefined && plivo.units !== "INR" && (
                  <span className="text-xs text-slate-400 font-sans font-normal">
                    (≈ ₹{Number(plivo.balance * 80).toFixed(2)})
                  </span>
                )}
              </div>
              <div className="flex items-center justify-between text-[11px] text-slate-500 mt-1">
                <span>Auto-Recharge:</span>
                <span className={plivo?.auto_recharge ? "text-emerald-600 font-semibold" : "text-slate-500"}>
                  {plivo?.auto_recharge ? "Enabled (Backup Card)" : plivo?.status === "not_configured" ? "Needs Auth ID" : "Disabled"}
                </span>
              </div>
              <div className="text-[10px] text-slate-400 mt-0.5">
                Warning threshold: ${plivo?.warning_threshold?.toFixed(2) || "20.00"}
              </div>
              {plivo?.error_message && plivo?.status !== "healthy" && (
                <div className="text-[10px] text-slate-500 bg-slate-50 p-1.5 rounded border border-slate-100 mt-1.5 truncate" title={plivo.error_message}>
                  {plivo.error_message}
                </div>
              )}
            </div>

            <div className="pt-2 border-t border-slate-100 flex items-center justify-between">
              <a
                href={plivo?.console_url || "https://console.plivo.com/billing/"}
                target="_blank"
                rel="noreferrer"
                className="text-[11px] text-[#fe6905] hover:underline font-semibold flex items-center gap-1"
              >
                Top Up Console <ExternalLink className="w-3 h-3" />
              </a>
            </div>
          </CardContent>
        </Card>

        {/* 2. Deepgram */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none flex flex-col justify-between">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <div className="flex items-center gap-2">
              <div className="p-1.5 rounded-lg bg-purple-50 text-purple-600 border border-purple-100">
                <Mic className="h-4 w-4" />
              </div>
              <div>
                <CardTitle className="text-xs font-semibold text-slate-900">Deepgram STT</CardTitle>
                <p className="text-[10px] text-slate-400">Live Transcription</p>
              </div>
            </div>
            {getStatusBadge(deepgram?.status || "not_configured", deepgram?.test_override)}
          </CardHeader>
          <CardContent className="px-4 pb-4 pt-1 space-y-3">
            <div>
              <div className="text-2xl font-bold font-mono text-slate-900 tracking-tight">
                {deepgram?.status === "payg_active"
                  ? "Active (PAYG)"
                  : deepgram?.balance !== null && deepgram?.balance !== undefined
                  ? `$${deepgram.balance.toFixed(2)}`
                  : deepgram?.status === "not_configured"
                  ? "Not Configured"
                  : "—"}
              </div>
              <div className="text-[11px] text-slate-500 mt-1">
                {deepgram?.status === "payg_active" ? (
                  <span className="text-blue-600 font-semibold">Live STT Active • Card Billed</span>
                ) : (
                  <span>Prepaid Balance: ${deepgram?.balance?.toFixed(2) || "0.00"}</span>
                )}
              </div>
              <div className="text-[10px] text-slate-400 mt-0.5">
                Warning threshold: ${deepgram?.warning_threshold?.toFixed(2) || "20.00"}
              </div>
              {deepgram?.error_message && deepgram?.status !== "healthy" && (
                <div className="text-[10px] text-slate-500 bg-slate-50 p-1.5 rounded border border-slate-100 mt-1.5 truncate" title={deepgram.error_message}>
                  {deepgram.error_message}
                </div>
              )}
            </div>

            <div className="pt-2 border-t border-slate-100 flex items-center justify-between">
              <a
                href={deepgram?.console_url || "https://console.deepgram.com/"}
                target="_blank"
                rel="noreferrer"
                className="text-[11px] text-[#fe6905] hover:underline font-semibold flex items-center gap-1"
              >
                Deepgram Console <ExternalLink className="w-3 h-3" />
              </a>
            </div>
          </CardContent>
        </Card>

        {/* 3. ElevenLabs */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none flex flex-col justify-between">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <div className="flex items-center gap-2">
              <div className="p-1.5 rounded-lg bg-orange-50 text-orange-600 border border-orange-100">
                <Volume2 className="h-4 w-4" />
              </div>
              <div>
                <CardTitle className="text-xs font-semibold text-slate-900">ElevenLabs TTS</CardTitle>
                <p className="text-[10px] text-slate-400">Premium Voice Synthesis</p>
              </div>
            </div>
            {getStatusBadge(elevenlabs?.status || "not_configured", elevenlabs?.test_override)}
          </CardHeader>
          <CardContent className="px-4 pb-4 pt-1 space-y-3">
            <div>
              <div className="text-2xl font-bold font-mono text-slate-900 tracking-tight">
                {elevenlabs?.balance !== null && elevenlabs?.balance !== undefined
                  ? `${elevenlabs.balance.toLocaleString()} chars`
                  : elevenlabs?.status === "not_configured"
                  ? "Not Configured"
                  : "—"}
              </div>

              {elevenlabs?.quota_limit && (
                <div className="space-y-1 mt-2">
                  <div className="w-full bg-slate-100 rounded-full h-1.5 overflow-hidden">
                    <div
                      className={`h-full rounded-full transition-all duration-500 ${
                        (elevenlabs.balance || 0) < 10000
                          ? "bg-red-500"
                          : (elevenlabs.balance || 0) < 50000
                          ? "bg-amber-500"
                          : "bg-emerald-500"
                      }`}
                      style={{
                        width: `${Math.min(
                          100,
                          Math.max(0, ((elevenlabs.balance || 0) / elevenlabs.quota_limit) * 100)
                        )}%`,
                      }}
                    />
                  </div>
                  <div className="flex justify-between text-[10px] text-slate-400">
                    <span>
                      {Math.round(((elevenlabs.balance || 0) / elevenlabs.quota_limit) * 100)}% left
                    </span>
                    <span>Limit: {elevenlabs.quota_limit.toLocaleString()}</span>
                  </div>
                </div>
              )}

              <div className="flex items-center justify-between text-[11px] text-slate-500 mt-2">
                <span>Overages:</span>
                <span className={elevenlabs?.overages_enabled ? "text-emerald-600 font-semibold" : "text-slate-500"}>
                  {elevenlabs?.overages_enabled ? "Enabled" : "Capped"}
                </span>
              </div>
            </div>

            <div className="pt-2 border-t border-slate-100 flex items-center justify-between">
              <a
                href={elevenlabs?.console_url || "https://elevenlabs.io/app/subscription"}
                target="_blank"
                rel="noreferrer"
                className="text-[11px] text-[#fe6905] hover:underline font-semibold flex items-center gap-1"
              >
                ElevenLabs Portal <ExternalLink className="w-3 h-3" />
              </a>
            </div>
          </CardContent>
        </Card>

        {/* 4. Smallest AI */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none flex flex-col justify-between">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <div className="flex items-center gap-2">
              <div className="p-1.5 rounded-lg bg-amber-50 text-amber-600 border border-amber-100">
                <Zap className="h-4 w-4" />
              </div>
              <div>
                <CardTitle className="text-xs font-semibold text-slate-900">Smallest AI</CardTitle>
                <p className="text-[10px] text-slate-400">Waves & Lightning TTS</p>
              </div>
            </div>
            {getStatusBadge(smallest?.status || "not_configured", smallest?.test_override)}
          </CardHeader>
          <CardContent className="px-4 pb-4 pt-1 space-y-3">
            <div>
              <div className="text-2xl font-bold font-mono text-slate-900 tracking-tight">
                {smallest?.balance !== null && smallest?.balance !== undefined
                  ? smallest.units === "USD" || smallest.units === "$"
                    ? `$${Number(smallest.balance).toFixed(2)}`
                    : `${Number(smallest.balance).toLocaleString(undefined, { maximumFractionDigits: 1 })} credits`
                  : smallest?.status === "payg_active"
                  ? "Active Subscription"
                  : smallest?.status === "not_configured"
                  ? "Not Configured"
                  : "—"}
              </div>

              {smallest?.quota_limit && smallest.units !== "USD" && (
                <div className="space-y-1 mt-2">
                  <div className="w-full bg-slate-100 rounded-full h-1.5 overflow-hidden">
                    <div
                      className={`h-full rounded-full transition-all duration-500 ${
                        (smallest.balance || 0) < 50
                          ? "bg-red-500"
                          : (smallest.balance || 0) < 500
                          ? "bg-amber-500"
                          : "bg-emerald-500"
                      }`}
                      style={{
                        width: `${Math.min(
                          100,
                          Math.max(0, ((smallest.balance || 0) / smallest.quota_limit) * 100)
                        )}%`,
                      }}
                    />
                  </div>
                  <div className="flex justify-between text-[10px] text-slate-400">
                    <span>
                      {Math.round(((smallest.balance || 0) / smallest.quota_limit) * 100)}% left
                    </span>
                    <span>Pool: {Number(smallest.quota_limit).toLocaleString()}</span>
                  </div>
                </div>
              )}

              <div className="text-[11px] text-slate-500 mt-1">
                Ultralow-latency voice credit pool
              </div>
              <div className="text-[10px] text-slate-400 mt-0.5">
                Warning threshold: {smallest?.units === "USD" ? `$${Number(smallest.warning_threshold || 5).toFixed(2)}` : `${smallest?.warning_threshold || 500} credits`}
              </div>
              {smallest?.error_message && smallest?.status !== "healthy" && (
                <div className="text-[10px] text-slate-500 bg-slate-50 p-1.5 rounded border border-slate-100 mt-1.5 truncate" title={smallest.error_message}>
                  {smallest.error_message}
                </div>
              )}
            </div>

            <div className="pt-2 border-t border-slate-100 flex items-center justify-between">
              <a
                href={smallest?.console_url || "https://smallest.ai/dashboard"}
                target="_blank"
                rel="noreferrer"
                className="text-[11px] text-[#fe6905] hover:underline font-semibold flex items-center gap-1"
              >
                Smallest Dashboard <ExternalLink className="w-3 h-3" />
              </a>
            </div>
          </CardContent>
        </Card>

        {/* 5. OpenAI Intelligence */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none flex flex-col justify-between">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <div className="flex items-center gap-2">
              <div className="p-1.5 rounded-lg bg-teal-50 text-teal-600 border border-teal-100">
                <Brain className="h-4 w-4" />
              </div>
              <div>
                <CardTitle className="text-xs font-semibold text-slate-900">OpenAI</CardTitle>
                <p className="text-[10px] text-slate-400">LLM Reasoning & STT</p>
              </div>
            </div>
            {getStatusBadge(openai?.status || "not_configured", openai?.test_override)}
          </CardHeader>
          <CardContent className="px-4 pb-4 pt-1 space-y-3">
            <div>
              <div className="text-2xl font-bold font-mono text-slate-900 tracking-tight flex items-baseline gap-1.5 flex-wrap">
                <span>
                  {openai?.balance !== null && openai?.balance !== undefined
                    ? `$${Number(openai.balance).toFixed(2)}`
                    : openai?.status === "payg_active"
                    ? "Active (PAYG)"
                    : openai?.status === "not_configured"
                    ? "Not Configured"
                    : "—"}
                </span>
                {openai?.balance !== null && openai?.balance !== undefined && (
                  <span className="text-xs text-slate-400 font-sans font-normal">
                    MTD Spend
                  </span>
                )}
              </div>

              <div className="text-[11px] text-slate-500 mt-1">
                {openai?.balance !== null && openai?.balance !== undefined
                  ? "Month-to-date usage · Postpaid card billed"
                  : "Postpaid card billing · Reasoning & models"}
              </div>
              <div className="text-[10px] text-slate-400 mt-0.5 truncate" title={openai?.error_message || "Active STT/LLM Key • Card Billed"}>
                {openai?.error_message || "Active STT/LLM Key • Card Billed"}
              </div>
            </div>

            <div className="pt-2 border-t border-slate-100 flex items-center justify-between">
              <a
                href={openai?.console_url || "https://platform.openai.com/settings/organization/billing/overview"}
                target="_blank"
                rel="noreferrer"
                className="text-[11px] text-[#fe6905] hover:underline font-semibold flex items-center gap-1"
              >
                OpenAI Billing <ExternalLink className="w-3 h-3" />
              </a>
            </div>
          </CardContent>
        </Card>

        {/* 6. Sarvam AI */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none flex flex-col justify-between">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <div className="flex items-center gap-2">
              <div className="p-1.5 rounded-lg bg-indigo-50 text-indigo-600 border border-indigo-100">
                <Languages className="h-4 w-4" />
              </div>
              <div>
                <CardTitle className="text-xs font-semibold text-slate-900">Sarvam AI</CardTitle>
                <p className="text-[10px] text-slate-400">Indic LLM, STT & Bulbul TTS</p>
              </div>
            </div>
            {getStatusBadge(sarvam?.status || "not_configured", sarvam?.test_override)}
          </CardHeader>
          <CardContent className="px-4 pb-4 pt-1 space-y-3">
            <div>
              <div className="text-2xl font-bold font-mono text-slate-900 tracking-tight flex items-baseline gap-1.5 flex-wrap">
                <span>
                  {sarvam?.balance !== null && sarvam?.balance !== undefined
                    ? `${Number(sarvam.balance).toLocaleString()} credits`
                    : sarvam?.status === "healthy" || sarvam?.status === "payg_active"
                    ? "Active Credits"
                    : sarvam?.status === "not_configured"
                    ? "Not Configured"
                    : "—"}
                </span>
                {sarvam?.balance !== null && sarvam?.balance !== undefined && (
                  <span className="text-xs text-slate-400 font-sans font-normal">
                    (₹{sarvam.balance})
                  </span>
                )}
              </div>

              <div className="text-[11px] text-slate-500 mt-1">
                Unified Indian voice & language credit pool
              </div>
              <div className="text-[10px] text-slate-400 mt-0.5 truncate" title={sarvam?.error_message || "Active Indic Voice & Model Pool"}>
                {sarvam?.error_message || "Active Indic Voice & Model Pool"}
              </div>
            </div>

            <div className="pt-2 border-t border-slate-100 flex items-center justify-between">
              <a
                href={sarvam?.console_url || "https://dashboard.sarvam.ai"}
                target="_blank"
                rel="noreferrer"
                className="text-[11px] text-[#fe6905] hover:underline font-semibold flex items-center gap-1"
              >
                Sarvam Console <ExternalLink className="w-3 h-3" />
              </a>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* $1.00 Safety Override Test Dialog */}
      <Dialog open={testModalOpen} onOpenChange={setTestModalOpen}>
        <DialogContent className="sm:max-w-md bg-white">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-base">
              <FlaskConical className="w-4 h-4 text-amber-600" />
              Test $1.00 Platform Safety Stop
            </DialogTitle>
            <DialogDescription className="text-xs text-slate-500">
              Simulate a vendor balance dropping below $1.00 USD without corrupting historical snapshots.
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-3 py-1 text-xs">
            <div className="p-2.5 rounded-lg bg-amber-50 border border-amber-200 text-amber-900">
              Live impact right now: <strong>{safetyStatus?.running_campaigns ?? 0}</strong> running/syncing
              campaign(s), <strong>{safetyStatus?.active_calls ?? 0}</strong> active live call(s) (active calls
              finish naturally).
            </div>

            <div className="space-y-1">
              <Label className="text-xs">Target Vendor</Label>
              <select
                value={testVendor}
                onChange={(e) => setTestVendor(e.target.value)}
                className="w-full h-8 rounded-md border border-slate-200 bg-white px-2.5 text-xs"
              >
                <option value="smallest">Smallest AI (Waves TTS)</option>
                <option value="plivo">Plivo Telephony</option>
                <option value="deepgram">Deepgram STT</option>
                <option value="sarvam">Sarvam AI</option>
                <option value="elevenlabs">ElevenLabs Voice TTS</option>
                <option value="openai">OpenAI Intelligence</option>
              </select>
            </div>

            <div className="space-y-1">
              <Label className="text-xs">Simulated Balance (USD)</Label>
              <div className="flex items-center gap-2">
                <Input
                  type="number"
                  step="0.01"
                  min="0"
                  max="5"
                  value={testBalanceUsd}
                  onChange={(e) => setTestBalanceUsd(e.target.value)}
                  className="h-8 text-xs font-mono"
                />
                {["0.99", "0.50", "0.00"].map((preset) => (
                  <Button
                    key={preset}
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => setTestBalanceUsd(preset)}
                    className="h-8 text-[11px] font-mono px-2"
                  >
                    ${preset}
                  </Button>
                ))}
              </div>
            </div>

            <div className="space-y-1">
              <Label className="text-xs">Auto-Expire TTL (Minutes)</Label>
              <div className="flex items-center gap-2">
                {["5", "10", "30"].map((mins) => (
                  <Button
                    key={mins}
                    type="button"
                    size="sm"
                    variant={testTtlMinutes === mins ? "default" : "outline"}
                    onClick={() => setTestTtlMinutes(mins)}
                    className="h-7 text-xs px-3"
                  >
                    {mins}m
                  </Button>
                ))}
              </div>
            </div>

            <div className="space-y-1.5 pt-1">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={testPauseCampaigns}
                  onChange={(e) => setTestPauseCampaigns(e.target.checked)}
                />
                <span>Pause running campaigns gracefully</span>
              </label>
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={testBlockCalls}
                  onChange={(e) => setTestBlockCalls(e.target.checked)}
                />
                <span>Block new call starts (/billing/check-quota)</span>
              </label>
            </div>
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setTestModalOpen(false)}
              className="h-8 text-xs"
            >
              Cancel
            </Button>
            <Button
              type="button"
              size="sm"
              disabled={testSubmitting}
              onClick={handleRunSafetyTest}
              className="h-8 text-xs bg-red-600 hover:bg-red-700 text-white"
            >
              {testSubmitting ? "Triggering..." : "Trigger Safety Override"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Manual Maintenance ("Down Talkar") Confirmation Dialog */}
      <Dialog open={maintModalOpen} onOpenChange={setMaintModalOpen}>
        <DialogContent className="sm:max-w-md bg-white">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 text-base text-red-700">
              <PowerOff className="w-4 h-4 text-red-600" />
              Enable Maintenance Mode (Pause Talkar)
            </DialogTitle>
            <DialogDescription className="text-xs text-slate-500">
              Gracefully pauses all running campaigns and blocks new calls without dropping active live calls.
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-3 py-1 text-xs">
            <div className="p-2.5 rounded-lg bg-red-50 border border-red-200 text-red-900">
              Right now: <strong>{safetyStatus?.running_campaigns ?? 0}</strong> running/syncing campaign(s)
              will be paused; <strong>{safetyStatus?.active_calls ?? 0}</strong> active live call(s) will finish
              naturally.
            </div>

            <div className="space-y-1">
              <Label className="text-xs">Maintenance Reason</Label>
              <Input
                value={maintReason}
                onChange={(e) => setMaintReason(e.target.value)}
                placeholder="e.g. Scheduled deployment / carrier upgrade"
                className="h-8 text-xs"
              />
            </div>

            <label className="flex items-center gap-2 cursor-pointer pt-1">
              <input
                type="checkbox"
                checked={maintPauseCampaigns}
                onChange={(e) => setMaintPauseCampaigns(e.target.checked)}
              />
              <span>Gracefully pause all running campaigns</span>
            </label>
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setMaintModalOpen(false)}
              className="h-8 text-xs"
            >
              Cancel
            </Button>
            <Button
              type="button"
              size="sm"
              disabled={maintSubmitting}
              onClick={handleEnableMaintenance}
              className="h-8 text-xs bg-red-600 hover:bg-red-700 text-white"
            >
              {maintSubmitting ? "Pausing..." : "Pause Talkar Now"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
