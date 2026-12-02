"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { adminFetch } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { VendorBalancesWidget } from "@/components/VendorBalancesWidget";
import {
  PhoneCall,
  Activity,
  Wallet,
  TrendingUp,
  Users,
  RefreshCw,
  ArrowUpRight,
  Clock,
  AlertTriangle,
  Sliders,
} from "lucide-react";

interface OverviewSummary {
  active_live_calls: number;
  running_campaigns: number;
  total_calls_all_time: number;
  total_minutes_all_time: number;
  total_revenue_all_time_paise: number;
  total_calls_today: number;
  total_minutes_today: number;
  total_revenue_today_paise: number;
  total_platform_balance_paise: number;
  low_balance_wallets_count: number;
  zero_balance_wallets_count: number;
  active_customers_count: number;
  pending_applications_count: number;
  updated_at: string;
}

function formatINR(paise: number): string {
  const rupees = paise / 100;
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(rupees);
}

export default function AdminOverviewPage() {
  const [summary, setSummary] = useState<OverviewSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const fetchSummary = useCallback(async (isManual = false) => {
    if (isManual) setRefreshing(true);
    try {
      const res = await adminFetch("/admin/overview/summary");
      if (res.ok) {
        setSummary(await res.json());
      }
    } catch (e) {
      console.error("Failed to fetch admin overview summary:", e);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    fetchSummary(false);
    const interval = setInterval(() => fetchSummary(false), 10000);
    return () => clearInterval(interval);
  }, [fetchSummary]);

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-2 border-b border-slate-200/70">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">
            Platform Command Center
          </h1>
          <p className="text-xs text-slate-500 mt-1">
            Live call telemetry, cumulative volume, customer float, upstream vendor balances, and maintenance controls.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Link href="/profitability">
            <Button size="sm" variant="outline" className="h-8 text-xs border-slate-200 bg-white">
              <Sliders className="w-3.5 h-3.5 mr-1.5 text-slate-500" />
              Pricing Settings
            </Button>
          </Link>
          <Button
            size="sm"
            variant="outline"
            onClick={() => fetchSummary(true)}
            disabled={refreshing}
            className="h-8 text-xs border-slate-200 bg-white"
          >
            <RefreshCw className={`w-3.5 h-3.5 mr-1.5 ${refreshing ? "animate-spin text-[#fe6905]" : "text-slate-500"}`} />
            Refresh
          </Button>
        </div>
      </div>

      {/* Top KPI Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-4">
        {/* 1. Active Live Calls */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <CardTitle className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
              Active Live Calls
            </CardTitle>
            <div className="p-1.5 rounded-lg bg-emerald-50 text-emerald-600 border border-emerald-100">
              <Activity className="h-3.5 w-3.5" />
            </div>
          </CardHeader>
          <CardContent className="px-4 pb-4">
            <div className="text-2xl font-bold font-mono text-slate-900">
              {loading ? "—" : summary?.active_live_calls ?? 0}
            </div>
            <div className="text-[11px] text-slate-500 mt-1 flex items-center justify-between">
              <span>Running campaigns:</span>
              <Badge variant="outline" className="text-[10px] font-mono px-1.5 py-0">
                {summary?.running_campaigns ?? 0}
              </Badge>
            </div>
          </CardContent>
        </Card>

        {/* 2. Total Calls Run Till Now */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <CardTitle className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
              Total Calls Run
            </CardTitle>
            <div className="p-1.5 rounded-lg bg-blue-50 text-blue-600 border border-blue-100">
              <PhoneCall className="h-3.5 w-3.5" />
            </div>
          </CardHeader>
          <CardContent className="px-4 pb-4">
            <div className="text-2xl font-bold font-mono text-slate-900">
              {loading ? "—" : (summary?.total_calls_all_time ?? 0).toLocaleString("en-IN")}
            </div>
            <div className="text-[11px] text-slate-500 mt-1 flex items-center gap-1">
              <Clock className="w-3 h-3 text-slate-400" />
              <span>
                {(summary?.total_minutes_all_time ?? 0).toLocaleString("en-IN")} mins · Today:{" "}
                <strong>{summary?.total_calls_today ?? 0}</strong>
              </span>
            </div>
          </CardContent>
        </Card>

        {/* 3. Platform Wallet Float */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <CardTitle className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
              Platform Wallet Float
            </CardTitle>
            <div className="p-1.5 rounded-lg bg-amber-50 text-amber-600 border border-amber-100">
              <Wallet className="h-3.5 w-3.5" />
            </div>
          </CardHeader>
          <CardContent className="px-4 pb-4">
            <div className="text-2xl font-bold font-mono text-slate-900">
              {loading ? "—" : formatINR(summary?.total_platform_balance_paise ?? 0)}
            </div>
            <div className="text-[11px] text-slate-500 mt-1 flex items-center gap-1">
              <AlertTriangle className="w-3 h-3 text-amber-500" />
              <span>
                {summary?.low_balance_wallets_count ?? 0} low · {summary?.zero_balance_wallets_count ?? 0} empty
              </span>
            </div>
          </CardContent>
        </Card>

        {/* 4. Billed Revenue */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <CardTitle className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
              Billed Revenue
            </CardTitle>
            <div className="p-1.5 rounded-lg bg-purple-50 text-purple-600 border border-purple-100">
              <TrendingUp className="h-3.5 w-3.5" />
            </div>
          </CardHeader>
          <CardContent className="px-4 pb-4">
            <div className="text-2xl font-bold font-mono text-slate-900">
              {loading ? "—" : formatINR(summary?.total_revenue_all_time_paise ?? 0)}
            </div>
            <div className="text-[11px] text-slate-500 mt-1 flex items-center justify-between">
              <span>Today: {formatINR(summary?.total_revenue_today_paise ?? 0)}</span>
              <Link href="/profitability" className="text-[#fe6905] hover:underline font-medium flex items-center">
                Margins <ArrowUpRight className="w-3 h-3" />
              </Link>
            </div>
          </CardContent>
        </Card>

        {/* 5. Customers & Applications */}
        <Card className="bg-white border border-slate-200/80 rounded-xl shadow-none">
          <CardHeader className="flex flex-row items-center justify-between pb-2 p-4">
            <CardTitle className="text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
              Active Customers
            </CardTitle>
            <div className="p-1.5 rounded-lg bg-slate-100 text-slate-700 border border-slate-200">
              <Users className="h-3.5 w-3.5" />
            </div>
          </CardHeader>
          <CardContent className="px-4 pb-4">
            <div className="text-2xl font-bold font-mono text-slate-900">
              {loading ? "—" : summary?.active_customers_count ?? 0}
            </div>
            <div className="text-[11px] text-slate-500 mt-1 flex items-center justify-between">
              <span>Pending approvals:</span>
              <Link href="/applications" className="text-[#fe6905] hover:underline font-semibold">
                {summary?.pending_applications_count ?? 0} queue →
              </Link>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* Upstream Vendor Balances, Maintenance Mode ("Turn Off Talkar") & $1 Safety Guard */}
      <VendorBalancesWidget />
    </div>
  );
}
