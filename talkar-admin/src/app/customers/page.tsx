"use client";

import { adminFetch } from "@/lib/api";
import React, { useEffect, useState } from "react";
import { Card, CardContent } from "@/components/ui/card";
import { Table, TableHeader, TableRow, TableHead, TableBody, TableCell } from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useRouter } from "next/navigation";
import { Users, Search, ChevronRight, KeyRound, X } from "lucide-react";

const MANAGED_PROVIDERS = ["openai", "sarvam", "smallest", "deepgram", "elevenlabs"];

export default function CustomersPage() {
  const [customers, setCustomers] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [rotateOpen, setRotateOpen] = useState(false);
  const [rotateProvider, setRotateProvider] = useState("openai");
  const [customProvider, setCustomProvider] = useState("");
  const [useEnvKey, setUseEnvKey] = useState(true);
  const [newApiKey, setNewApiKey] = useState("");
  const [oldApiKey, setOldApiKey] = useState("");
  const [replaceAllForProvider, setReplaceAllForProvider] = useState(true);
  const [rotateBusy, setRotateBusy] = useState(false);
  const [rotateError, setRotateError] = useState("");
  const [rotateResult, setRotateResult] = useState<any>(null);
  const router = useRouter();

  useEffect(() => {
    fetchCustomers();
  }, []);

  const fetchCustomers = async () => {
    try {
      const res = await adminFetch(`/admin/customers`);
      if (res.ok) {
        const data = await res.json();
        setCustomers(data);
      }
    } catch (e) {
      console.error(e);
    } finally {
      setLoading(false);
    }
  };

  const handleRotateProviderKey = async (dryRun: boolean) => {
    setRotateBusy(true);
    setRotateError("");
    try {
      const targetProvider =
        rotateProvider === "custom" ? customProvider.trim().toLowerCase() : rotateProvider;
      const isManaged = MANAGED_PROVIDERS.includes(targetProvider);
      const res = await adminFetch("/admin/rotate-provider-key", {
        method: "POST",
        body: JSON.stringify({
          provider: targetProvider,
          use_env_key: isManaged ? useEnvKey : false,
          new_api_key: !isManaged || !useEnvKey ? newApiKey.trim() : undefined,
          old_api_key: !replaceAllForProvider ? oldApiKey.trim() : undefined,
          replace_all_for_provider: replaceAllForProvider,
          dry_run: dryRun,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        setRotateError(data?.detail || "Key rotation failed");
      } else {
        setRotateResult(data);
      }
    } catch (e: any) {
      setRotateError(e?.message || "Network error");
    } finally {
      setRotateBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Page Header */}
      <div className="flex justify-between items-center pb-2 border-b border-slate-200/70">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900 flex items-center gap-2.5">
            Customer Directory
          </h1>
          <p className="text-xs text-slate-500 mt-1">
            View, inspect, and configure accounts for all Talkar customers.
          </p>
        </div>
        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            setRotateError("");
            setRotateResult(null);
            setRotateOpen(true);
          }}
          className="h-8 px-3 text-xs font-medium border-slate-200 bg-white hover:bg-slate-50 text-slate-700 shadow-none cursor-pointer"
        >
          <KeyRound className="w-3.5 h-3.5 mr-1.5 text-[#fe6905]" />
          Rotate Provider Key
        </Button>
      </div>

      {/* Search Filter */}
      <div className="relative max-w-sm">
        <Search className="absolute left-3 top-2.5 h-4 w-4 text-slate-400 pointer-events-none" />
        <Input 
          placeholder="Search by company or email..." 
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="pl-9 h-9 text-xs bg-white border-slate-200 text-slate-800 placeholder:text-slate-400"
        />
      </div>

      <Card className="bg-white border border-slate-200/80 rounded-xl overflow-hidden shadow-none">
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow className="bg-slate-50/70 border-b border-slate-200/80 hover:bg-slate-50/70">
                <TableHead className="text-slate-600 font-semibold text-xs py-3">ID</TableHead>
                <TableHead className="text-slate-600 font-semibold text-xs py-3">Company</TableHead>
                <TableHead className="text-slate-600 font-semibold text-xs py-3">Contact</TableHead>
                <TableHead className="text-slate-600 font-semibold text-xs py-3">Status</TableHead>
                <TableHead className="text-right text-slate-600 font-semibold text-xs py-3 pr-4">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {loading ? (
                <TableRow>
                  <TableCell colSpan={5} className="text-center py-12 text-slate-400 text-xs">
                    <div className="w-5 h-5 border-2 border-[#fe6905] border-t-transparent rounded-full animate-spin mx-auto mb-2" />
                    Loading customers...
                  </TableCell>
                </TableRow>
              ) : customers.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={5} className="text-center py-12 text-slate-400 text-xs">
                    No customers registered yet.
                  </TableCell>
                </TableRow>
              ) : (
                customers.filter(c => {
                  const comp = (c.company_name || c.onboarding_form?.businessName || c.onboarding_form?.company_name || c.contact_name || "").toLowerCase();
                  const email = (c.contact_email || "").toLowerCase();
                  const q = search.toLowerCase();
                  return comp.includes(q) || email.includes(q);
                }).map((c) => {
                  const displayCompany = c.company_name?.trim() || c.onboarding_form?.businessName || c.onboarding_form?.company_name || c.contact_name || (c.contact_email ? c.contact_email.split("@")[0] : "—");
                  return (
                  <TableRow key={c.id} className="border-b border-slate-100 hover:bg-slate-50/50 transition-colors">
                    <TableCell className="font-mono text-xs text-slate-400">#{c.id}</TableCell>
                    <TableCell className="text-xs font-semibold text-slate-900">{displayCompany}</TableCell>
                    <TableCell className="text-xs">
                      <div className="text-slate-800 font-medium">{c.contact_name}</div>
                      <span className="text-[11px] text-slate-500">{c.contact_email}</span>
                    </TableCell>
                    <TableCell className="text-xs">
                      <Badge className={c.status === 'active' ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : 'bg-slate-100 text-slate-700 border-slate-200'}>
                        {c.status.replace("_", " ")}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-right pr-4">
                      <Button 
                        variant="outline" 
                        size="sm" 
                        onClick={() => router.push(`/customers/${c.id}`)}
                        className="h-7 px-2.5 text-xs font-medium border-slate-200 bg-white hover:bg-slate-50 text-slate-700 shadow-none cursor-pointer"
                      >
                        Manage <ChevronRight className="w-3.5 h-3.5 ml-1 text-slate-400" />
                      </Button>
                    </TableCell>
                  </TableRow>
                  );
                })
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      {rotateOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4">
          <div className="w-full max-w-lg rounded-xl bg-white border border-slate-200 p-5 shadow-xl space-y-4">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">Rotate Provider API Key</h2>
                <p className="text-[11px] text-slate-500 mt-0.5">
                  Updates only <code className="text-slate-700">api_key</code> for matching provider slots—models, plans, and overrides stay intact.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setRotateOpen(false)}
                className="text-slate-400 hover:text-slate-600 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="space-y-3 text-xs">
              <div>
                <label className="block font-medium text-slate-700 mb-1">Provider</label>
                <select
                  value={rotateProvider}
                  onChange={(e) => {
                    const val = e.target.value;
                    setRotateProvider(val);
                    if (val === "custom") setUseEnvKey(false);
                    setRotateResult(null);
                  }}
                  className="w-full h-9 rounded-md border border-slate-200 bg-white px-2.5 text-xs text-slate-800"
                >
                  <option value="openai">OpenAI (openai)</option>
                  <option value="sarvam">Sarvam (sarvam)</option>
                  <option value="smallest">Smallest AI (smallest)</option>
                  <option value="deepgram">Deepgram (deepgram)</option>
                  <option value="elevenlabs">ElevenLabs (elevenlabs)</option>
                  <option value="custom">Other / Custom Provider...</option>
                </select>
                {rotateProvider === "custom" && (
                  <Input
                    placeholder="e.g. anthropic, google, groq, azure, cartesia"
                    value={customProvider}
                    onChange={(e) => setCustomProvider(e.target.value)}
                    className="mt-2 h-8 text-xs"
                  />
                )}
              </div>

              {MANAGED_PROVIDERS.includes(rotateProvider) && (
                <label className="flex items-center gap-2 text-slate-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={useEnvKey}
                    onChange={(e) => setUseEnvKey(e.target.checked)}
                  />
                  <span>Use current server <code className="text-slate-900">.env</code> key for this provider</span>
                </label>
              )}

              {(!MANAGED_PROVIDERS.includes(rotateProvider) || !useEnvKey) && (
                <div>
                  <label className="block font-medium text-slate-700 mb-1">New API Key</label>
                  <Input
                    type="password"
                    placeholder="Paste new provider API key..."
                    value={newApiKey}
                    onChange={(e) => setNewApiKey(e.target.value)}
                    className="h-8 text-xs font-mono"
                  />
                </div>
              )}

              <div className="space-y-2 pt-1 border-t border-slate-100">
                <label className="flex items-center gap-2 text-slate-700 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={replaceAllForProvider}
                    onChange={(e) => setReplaceAllForProvider(e.target.checked)}
                  />
                  <span>Replace all keys for this provider across all accounts</span>
                </label>
                {!replaceAllForProvider && (
                  <Input
                    type="password"
                    placeholder="Only replace slots matching compromised old key..."
                    value={oldApiKey}
                    onChange={(e) => setOldApiKey(e.target.value)}
                    className="h-8 text-xs font-mono"
                  />
                )}
              </div>

              {rotateError && (
                <div className="rounded-md bg-red-50 border border-red-200 px-3 py-2 text-red-700">
                  {rotateError}
                </div>
              )}

              {rotateResult && (
                <div className="rounded-md bg-slate-50 border border-slate-200 px-3 py-2 text-slate-700 space-y-1">
                  <div className="font-semibold">
                    {rotateResult.dry_run ? "Dry-Run Preview" : "Rotation Applied"} ({rotateResult.provider})
                  </div>
                  <div className="grid grid-cols-2 gap-1 text-[11px]">
                    <span>Orgs scanned: {rotateResult.orgs_scanned}</span>
                    <span>Orgs updated: {rotateResult.orgs_updated}</span>
                    <span>Workflows updated: {rotateResult.workflows_updated}</span>
                    <span>Definitions updated: {rotateResult.definitions_updated}</span>
                    <span>Slots updated: {rotateResult.slots_updated}</span>
                    <span>Skipped (other key): {rotateResult.slots_skipped_other_key}</span>
                  </div>
                </div>
              )}
            </div>

            <div className="flex justify-end gap-2 pt-2 border-t border-slate-100">
              <Button
                variant="outline"
                size="sm"
                disabled={rotateBusy}
                onClick={() => handleRotateProviderKey(true)}
                className="h-8 text-xs cursor-pointer"
              >
                {rotateBusy ? "Running..." : "Preview (Dry Run)"}
              </Button>
              <Button
                size="sm"
                disabled={rotateBusy}
                onClick={() => handleRotateProviderKey(false)}
                className="h-8 text-xs bg-[#fe6905] hover:bg-[#e55d00] text-white cursor-pointer"
              >
                {rotateBusy ? "Applying..." : "Apply to All Accounts"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
