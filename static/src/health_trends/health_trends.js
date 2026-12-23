/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { Layout } from "@web/search/layout";

// Every health metric gets its own small chart on one screen (Nguyen's
// request 23/12/2026) instead of one big graph with a Measures dropdown.
// Clicking a chart opens the detailed health-report list.
const METRICS = [
    { field: "disk_used_pct", label: _t("Disk Used (%)"), unit: "%" },
    { field: "disk_free_gb", label: _t("Disk Free (GB)"), unit: " GB" },
    { field: "mem_available_mb", label: _t("Memory Available (MB)"), unit: " MB" },
    { field: "mem_total_mb", label: _t("Memory Total (MB)"), unit: " MB" },
    { field: "load1", label: _t("Load 1m"), unit: "" },
    { field: "load5", label: _t("Load 5m"), unit: "" },
    { field: "backup_age_hours", label: _t("Backup Age (hours)"), unit: " h" },
    { field: "backup_size_mb", label: _t("Backup Size (MB)"), unit: " MB" },
    { field: "ssh_failed", label: _t("SSH Failed Logins"), unit: "" },
    { field: "new_users_24h", label: _t("New Users (24h)"), unit: "" },
    { field: "cpus", label: _t("CPUs"), unit: "" },
];

const COLORS = [
    "#714B67", "#017E84", "#E46F78", "#F4A460", "#5B8DB8",
    "#7FB069", "#BC6C25", "#606C38", "#9D4EDD", "#277DA1",
];

const CHART_W = 320;
const CHART_H = 110;
const PAD = 8;

function formatValue(value, unit) {
    if (value === undefined || value === null) {
        return "-";
    }
    const rounded = Math.abs(value) >= 100 ? Math.round(value) : Math.round(value * 10) / 10;
    return `${rounded}${unit}`;
}

export class HealthTrendsDashboard extends Component {
    static template = "it_support_management.HealthTrendsDashboard";
    static components = { Layout };
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.customerId = this.props.action?.context?.customer_id || false;
        this.state = useState({
            days: 30,
            loading: true,
            metrics: [],
            schools: [],
            hasData: false,
        });
        onWillStart(() => this.loadData());
    }

    async setDays(days) {
        this.state.days = days;
        await this.loadData();
    }

    async loadData() {
        this.state.loading = true;
        const since = new Date(Date.now() - this.state.days * 24 * 3600 * 1000);
        const sinceStr = since.toISOString().slice(0, 19).replace("T", " ");
        const domain = [["reported_at", ">=", sinceStr]];
        if (this.customerId) {
            domain.push(["customer_id", "=", this.customerId]);
        }
        const fields = ["customer_id", "reported_at", ...METRICS.map((m) => m.field)];
        const reports = await this.orm.searchRead(
            "it.support.health.report", domain, fields,
            { order: "reported_at asc", limit: 5000 }
        );

        // Group reports by school, stable order by school name.
        const bySchool = new Map();
        for (const report of reports) {
            const [id, name] = report.customer_id;
            if (!bySchool.has(id)) {
                bySchool.set(id, { id, name, reports: [] });
            }
            bySchool.get(id).reports.push(report);
        }
        const schools = [...bySchool.values()].sort((a, b) => a.name.localeCompare(b.name));
        schools.forEach((school, i) => {
            school.color = COLORS[i % COLORS.length];
        });

        const times = reports.map((r) => new Date(r.reported_at.replace(" ", "T") + "Z").getTime());
        const tMin = times.length ? Math.min(...times) : 0;
        const tMax = times.length ? Math.max(...times) : 1;
        const tSpan = Math.max(tMax - tMin, 1);

        this.state.metrics = METRICS.map((metric) => {
            let vMin = Infinity;
            let vMax = -Infinity;
            for (const report of reports) {
                const v = report[metric.field];
                if (typeof v === "number") {
                    vMin = Math.min(vMin, v);
                    vMax = Math.max(vMax, v);
                }
            }
            if (!isFinite(vMin)) {
                vMin = 0;
                vMax = 1;
            }
            if (vMax === vMin) {
                vMax = vMin + 1;
            }
            const series = schools.map((school) => {
                const points = school.reports.map((report) => {
                    const t = new Date(report.reported_at.replace(" ", "T") + "Z").getTime();
                    const x = PAD + ((t - tMin) / tSpan) * (CHART_W - 2 * PAD);
                    const v = report[metric.field] || 0;
                    const y = CHART_H - PAD - ((v - vMin) / (vMax - vMin)) * (CHART_H - 2 * PAD);
                    return `${x.toFixed(1)},${y.toFixed(1)}`;
                });
                const last = school.reports[school.reports.length - 1];
                return {
                    schoolId: school.id,
                    name: school.name,
                    color: school.color,
                    points: points.join(" "),
                    singlePoint: points.length === 1 ? points[0].split(",") : null,
                    latest: formatValue(last ? last[metric.field] : null, metric.unit),
                };
            });
            return {
                ...metric,
                series,
                minLabel: formatValue(vMin, metric.unit),
                maxLabel: formatValue(vMax, metric.unit),
            };
        });
        this.state.schools = schools.map(({ id, name, color }) => ({ id, name, color }));
        this.state.hasData = reports.length > 0;
        this.state.loading = false;
    }

    openDetail(metric) {
        const domain = [];
        if (this.customerId) {
            domain.push(["customer_id", "=", this.customerId]);
        }
        this.action.doAction({
            type: "ir.actions.act_window",
            name: `${_t("Health Reports")} — ${metric.label}`,
            res_model: "it.support.health.report",
            view_mode: "list,form,graph,pivot",
            domain,
            context: { search_default_group_customer: 1 },
        });
    }
}

registry.category("actions").add("it_support_health_trends", HealthTrendsDashboard);
