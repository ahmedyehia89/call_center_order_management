import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { serializeDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { consoleLabels } from "./labels";
import { Component, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";

const { DateTime } = luxon;
const ORDER = "call.center.order";
const SESSION = "call.center.agent.session";
const CALL = "call.center.call";

export class CallCenterConsole extends Component {
    static template = "restaurant_call_center.Console";
    props = useProps({ ...standardActionServiceProps });

    setup() {
        this.labels = consoleLabels();
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.bus = useService("bus_service");
        this.action = useService("action");
        this.state = proxy({
            loading: true,
            locked: true,
            lockAgents: [],
            lockAgentId: 0,
            lockCode: "",
            lockError: "",
            token: "",
            agent: null,
            branches: [],
            categories: [],
            menuNext: null,
            menuTotal: 0,
            quote: null,
            currency: { symbol: "", position: "after", decimals: 2 },
            term: "",
            results: [],
            searched: false,
            customer: null,
            showNew: false,
            newCustomer: { name: "", phone: "", alt_phone: "", street: "", city: "" },
            showNewAddress: false,
            newAddress: { name: "", street: "", city: "" },
            orderType: "delivery",
            addressId: 0,
            branchId: 0,
            suggestedBranchId: 0,
            routeNote: "",
            deliveryFee: 0,
            latitude: 0,
            longitude: 0,
            overrideReason: "",
            menu: [],
            comboPicker: null,
            menuSearch: "",
            categId: 0,
            cart: [],
            paymentMethods: [],
            paymentMethodId: 0,
            internalNote: "",
            customerNote: "",
            isScheduled: false,
            scheduledAt: "",
            callId: 0,
            incoming: null,
            recent: [],
            showComplaint: false,
            complaintTypes: [],
            complaint: { subject: "", severity: "medium", description: "", order_id: 0, type_id: 0 },
            busy: false,
        });
        this.onIncoming = (payload) => {
            this.state.incoming = payload;
        };
        this.onOrderUpdate = (payload) => {
            const idx = this.state.recent.findIndex((o) => o.id === payload.id);
            if (idx >= 0) {
                this.state.recent[idx] = payload;
            } else {
                this.state.recent.unshift(payload);
            }
        };
        onWillStart(async () => {
            await this.loadLockScreen();
            this.state.loading = false;
        });
        this.quoteSeq = 0;
        this.pollTimer = setInterval(() => this.refreshRecent(), 30000);
        this.unsubIncoming = this.bus.subscribe("call_center_incoming_call", this.onIncoming);
        this.unsubUpdate = this.bus.subscribe("call_center_order_update", this.onOrderUpdate);
        onWillUnmount(() => {
            clearInterval(this.pollTimer);
            this.unsubIncoming && this.unsubIncoming();
            this.unsubUpdate && this.unsubUpdate();
        });
    }

    // ---------- helpers ----------
    money(amount) {
        const c = this.state.currency;
        const v = (amount || 0).toFixed(c.decimals);
        return c.position === "before" ? `${c.symbol} ${v}` : `${v} ${c.symbol}`;
    }
    fmtDate(str) {
        if (!str) {
            return "";
        }
        return DateTime.fromSQL(str, { zone: "utc" }).toLocal().toFormat("dd/MM HH:mm");
    }
    get cartTotal() {
        // tax-inclusive total from the server; the local sum is only a fallback while the quote loads
        return this.state.quote ? this.state.quote.total : this.state.cart.reduce((s, l) => s + l.qty * l.price, 0);
    }
    get needsOverride() {
        return (
            this.state.orderType === "delivery" &&
            this.state.suggestedBranchId &&
            this.state.branchId &&
            this.state.suggestedBranchId !== this.state.branchId
        );
    }
    get currentBranch() {
        return this.state.branches.find((b) => b.id === this.state.branchId);
    }
    queueText(order) {
        return order.queue_reason === "scheduled"
            ? _t("Queued: waiting for the scheduled time")
            : _t("Queued: waiting for an open POS session");
    }
    stateClass(st) {
        return (
            {
                taken: "text-bg-info",
                preparing: "text-bg-primary",
                ready: "text-bg-warning",
                out_for_delivery: "text-bg-warning",
                delivered: "text-bg-success",
                cancelled: "text-bg-danger",
            }[st] || "text-bg-secondary"
        );
    }
    handleError(error) {
        const name = (error && error.data && error.data.name) || "";
        if (name.endsWith("AccessError") && this.state.token) {
            this.lock();
        }
        const msg = (error && error.data && error.data.message) || error.message || String(error);
        this.notification.add(msg, { type: "danger" });
    }
    async call(model, method, args = []) {
        try {
            return await this.orm.call(model, method, args);
        } catch (error) {
            this.handleError(error);
            throw error;
        }
    }
    // every console RPC carries the session token; the employee is never sent by the browser
    rpc(method, args = []) {
        return this.call(ORDER, method, [this.state.token, ...args]);
    }
    rpcModel(model, method, args = []) {
        return this.call(model, method, [this.state.token, ...args]);
    }

    // ---------- employee lock screen & session ----------
    async loadLockScreen() {
        this.state.lockAgents = await this.call(SESSION, "console_lock_info", []);
        this.state.lockAgentId = this.state.lockAgents.length ? this.state.lockAgents[0].id : 0;
    }
    async unlock() {
        const res = await this.call(SESSION, "console_unlock", [this.state.lockAgentId, this.state.lockCode]);
        this.state.lockCode = "";
        if (!res.ok) {
            this.state.lockError = res.message;
            return;
        }
        this.state.lockError = "";
        this.state.token = res.token;
        const data = await this.rpc("console_bootstrap", []);
        this.state.agent = data.agent;
        this.state.branches = data.branches;
        this.state.currency = data.currency;
        this.state.recent = data.recent_orders;
        this.canCancel = data.can_cancel;
        this.state.complaintTypes = await this.rpcModel(
            "call.center.complaint", "console_get_complaint_types", []);
        this.state.locked = false;
    }
    onLockKey(ev) {
        if (ev.key === "Enter") {
            this.unlock();
        }
    }
    onPaymentMethodChange(ev) {
        const raw = ev.target.value;
        this.state.paymentMethodId = raw === "" ? 0 : Number(raw);
    }
    onComplaintOrderChange(ev) {
        const raw = ev.target.value;
        this.state.complaint.order_id = raw === "" ? 0 : Number(raw);
    }
    onLockAgentChange(ev) {
        const raw = ev.target.value;
        this.state.lockAgentId = raw === "" ? 0 : Number(raw);
    }
    onComplaintTypeChange(ev) {
        const raw = ev.target.value;
        this.state.complaint.type_id = raw === "" ? 0 : Number(raw);
        const type = this.state.complaintTypes.find((t) => t.id === this.state.complaint.type_id);
        if (type && type.default_severity) {
            this.state.complaint.severity = type.default_severity;
        }
    }
    onDeliveryFeeChange(ev) {
        const raw = ev.target.value;
        const value = raw === "" ? 0 : Number(raw);
        this.state.deliveryFee = Number.isFinite(value) ? Math.max(0, value) : 0;
        clearTimeout(this.deliveryFeeTimer);
        this.deliveryFeeTimer = setTimeout(() => this.refreshQuote(), 300);
    }
    lock() {
        this.state.token = "";
        this.state.locked = true;
        this.state.agent = null;
        this.resetAll();
        this.loadLockScreen();
    }
    async endSession() {
        if (this.state.token) {
            try {
                await this.orm.call(SESSION, "console_end_session", [this.state.token]);
            } catch (error) {
                this.handleError(error);
            }
        }
        this.lock();
    }
    async refreshRecent() {
        if (this.state.token) {
            try {
                this.state.recent = await this.orm.call(ORDER, "console_recent_orders", [this.state.token]);
            } catch (error) {
                this.handleError(error);
            }
        }
    }

    // ---------- caller lookup ----------
    async search() {
        const term = this.state.term.trim();
        if (term.length < 2) {
            return;
        }
        this.state.results = await this.rpc("console_search", [term]);
        this.state.searched = true;
        if (this.state.results.length === 1) {
            await this.selectCustomer(this.state.results[0]);
        }
    }
    onSearchKey(ev) {
        if (ev.key === "Enter") {
            this.search();
        }
    }
    async selectCustomer(customer) {
        this.state.customer = customer;
        this.state.results = [];
        this.state.searched = false;
        this.state.showNew = false;
        this.state.addressId = customer.addresses.length ? customer.addresses[0].id : 0;
        this.state.cart = [];
        this.state.quote = null;
        if (this.state.orderType === "delivery" && this.state.addressId) {
            await this.route();
        }
    }
    async answerIncoming() {
        const inc = this.state.incoming;
        this.state.incoming = null;
        this.state.term = inc.phone;
        this.state.callId = await this.rpcModel(CALL, "console_start_call", [
            inc.phone,
            inc.partner_id || false,
            inc.call_id,
        ]);
        await this.search();
        if (!this.state.customer) {
            this.state.showNew = true;
            this.state.newCustomer.phone = inc.phone;
        }
    }
    async startCall() {
        this.state.callId = await this.rpcModel(CALL, "console_start_call", [
            this.state.customer.phone,
            this.state.customer.id,
        ]);
    }
    dismissIncoming() {
        this.state.incoming = null;
    }
    async createCustomer() {
        const customer = await this.rpc("console_save_customer", [this.state.newCustomer]);
        this.state.newCustomer = { name: "", phone: "", alt_phone: "", street: "", city: "" };
        await this.selectCustomer(customer);
    }
    async saveAddress() {
        const customer = await this.rpc("console_save_address", [
            this.state.customer.id,
            this.state.newAddress,
        ]);
        this.state.customer = customer;
        this.state.showNewAddress = false;
        this.state.newAddress = { name: "", street: "", city: "" };
        this.state.addressId = customer.addresses[customer.addresses.length - 1].id;
        await this.route();
    }
    async saveNote(ev) {
        await this.rpc("console_update_note", [this.state.customer.id, ev.target.value]);
        this.state.customer.note = ev.target.value;
    }

    // ---------- routing, branch & menu ----------
    async onAddressChange(ev) {
        this.state.addressId = parseInt(ev.target.value);
        await this.route();
    }
    async setOrderType(type) {
        this.state.orderType = type;
        if (type === "delivery" && this.state.addressId) {
            await this.route();
        } else {
            this.state.routeNote = "";
            this.state.suggestedBranchId = 0;
            await this.loadPaymentMethods();
        }
    }
    async route() {
        if (!this.state.addressId) {
            return;
        }
        const res = await this.rpc("console_route", [this.state.addressId]);
        this.state.suggestedBranchId = res.branch_id;
        this.state.latitude = res.latitude || 0;
        this.state.longitude = res.longitude || 0;
        this.state.routeNote =
            res.reason + (res.distance !== null ? ` - ${res.distance.toFixed(1)} km` : "");
        this.state.deliveryFee = res.delivery_fee || 0;
        if (!res.geocoded) {
            this.state.routeNote += ` (${_t("address could not be geocoded")})`;
        }
        this.state.overrideReason = "";
        await this.setBranch(res.branch_id);
    }
    async onBranchChange(ev) {
        await this.setBranch(parseInt(ev.target.value));
    }
    async setBranch(id) {
        const previous = this.state.branchId;
        this.state.branchId = id;
        this.state.paymentMethodId = 0;
        this.state.categId = 0;
        this.state.menuSearch = "";
        if (id) {
            await Promise.all([this.loadMenu(), this.loadPaymentMethods()]);
            if (previous && previous !== id) {
                await this.recheckCart();
            } else {
                await this.refreshQuote();
            }
        } else {
            this.state.menu = [];
            this.state.categories = [];
        }
    }
    async loadMenu(append = false) {
        if (!this.state.branchId) {
            return;
        }
        const res = await this.rpc("console_get_menu", [
            this.state.branchId,
            this.state.menuSearch,
            this.state.categId || false,
            append ? this.state.menuNext || 0 : 0,
        ]);
        this.state.menu = append ? this.state.menu.concat(res.items) : res.items;
        this.state.menuNext = res.next_offset;
        this.state.menuTotal = res.total;
        if (res.categories) {
            this.state.categories = res.categories;
        }
    }
    loadMoreMenu() {
        return this.loadMenu(true);
    }
    // D18: re-check the cart against the new branch, tell the agent once
    async recheckCart() {
        const s = this.state;
        if (!s.cart.length) {
            return;
        }
        const res = await this.rpc("console_check_cart", [s.branchId, s.cart.map((l) => l.product_id)]);
        const removed = s.cart.filter((l) => res.unavailable[l.product_id]);
        s.cart = s.cart.filter((l) => !res.unavailable[l.product_id]);
        for (const line of s.cart) {
            if (res.prices[line.product_id] !== undefined) {
                line.price = res.prices[line.product_id];
            }
        }
        if (removed.length) {
            this.notification.add(
                _t("Removed from the cart (not available in this branch): ") + removed.map((l) => l.name).join(", "),
                { type: "warning", sticky: true }
            );
        }
        await this.refreshQuote();
    }
    // totals including tax come from the server: exactly what the register will charge
    async refreshQuote() {
        const s = this.state;
        const seq = ++this.quoteSeq;
        if (!s.cart.length || !s.branchId) {
            s.quote = null;
            return;
        }
        const res = await this.rpc("console_quote", [
            s.branchId,
            s.orderType,
            s.customer ? s.customer.id : false,
            s.cart.map((l) => ({ product_id: l.product_id, qty: l.qty, combos: l.combos || [] })),
            s.orderType === "delivery" ? s.deliveryFee : 0,
        ]);
        if (seq === this.quoteSeq) {
            s.quote = res.totals;
        }
    }
    async loadPaymentMethods() {
        if (!this.state.branchId) {
            return;
        }
        this.state.paymentMethods = await this.rpc("console_get_payment_methods", [
            this.state.branchId,
            this.state.orderType,
        ]);
    }
    onMenuSearch(ev) {
        this.state.menuSearch = ev.target.value;
        this.loadMenu();
    }
    onCategory(ev) {
        this.state.categId = parseInt(ev.target.value);
        this.loadMenu();
    }
    get menuHasMore() {
        return this.state.menuNext !== null && this.state.menuNext !== undefined;
    }

    // ---------- cart ----------
    async addToCart(product) {
        if (product.is_combo) {
            const data = await this.rpc("console_get_combo", [product.id, this.state.branchId]);
            this.state.comboPicker = { product: data.product, choices: data.choices,
                selections: data.choices.map((choice) => ({
                    combo_id: choice.combo_id,
                    items: choice.items.map((item) => ({ ...item, qty: 0 })),
                })) };
            return;
        }
        const line = this.state.cart.find((l) => l.product_id === product.id && !l.note);
        if (line) {
            line.qty += 1;
            this.refreshQuote();
        } else {
            this.state.cart.push({
                product_id: product.id,
                name: product.name,
                price: product.price,
                qty: 1,
                note: "",
                description: product.description,
            });
            this.refreshQuote();
        }
    }
    comboItemQty(selection, item, delta) {
        const choice = this.state.comboPicker.choices.find((c) => c.combo_id === selection.combo_id);
        const total = selection.items.reduce((sum, i) => sum + i.qty, 0);
        if (delta > 0 && total >= (choice.qty_max || 1)) {
            return;
        }
        item.qty = Math.max(0, item.qty + delta);
    }
    confirmCombo() {
        const picker = this.state.comboPicker;
        if (!picker) return;
        const combos = picker.selections.map((selection) => ({
            combo_id: selection.combo_id,
            items: selection.items.filter((item) => item.qty > 0).map((item) => ({
                combo_item_id: item.combo_item_id,
                qty: item.qty,
            })),
        }));
        if (combos.some((choice) => !choice.items.length)) {
            this.notification.add(_t("A choice requires at least one item."), { type: "warning" });
            return;
        }
        this.state.cart.push({
            product_id: picker.product.id,
            name: picker.product.name,
            price: picker.product.price,
            qty: 1,
            note: "",
            description: "",
            is_combo: true,
            combos,
        });
        this.state.comboPicker = null;
        this.refreshQuote();
    }
    changeQty(line, delta) {
        line.qty += delta;
        if (line.qty <= 0) {
            this.state.cart.splice(this.state.cart.indexOf(line), 1);
        }
        this.refreshQuote();
    }
    removeLine(line) {
        this.state.cart.splice(this.state.cart.indexOf(line), 1);
        this.refreshQuote();
    }
    async repeatLast() {
        const data = await this.rpc("console_repeat_last_order", [this.state.customer.id]);
        this.state.orderType = data.order_type;
        if (data.delivery_partner_id) {
            this.state.addressId = data.delivery_partner_id;
        }
        this.state.suggestedBranchId = data.branch_id;
        this.state.cart = [];
        await this.setBranch(data.branch_id);
        this.state.cart = data.lines;
        this.state.internalNote = data.internal_note;
        this.state.customerNote = data.customer_note;
        this.state.paymentMethodId = data.payment_method_id || 0;
        await this.refreshQuote();
        this.notification.add(
            data.skipped.length
                ? _t("Order cloned. Unavailable items skipped: ") + data.skipped.join(", ")
                : _t("Last order cloned into the cart."),
            { type: data.skipped.length ? "warning" : "success" }
        );
    }

    // ---------- place order ----------
    async placeOrder() {
        const s = this.state;
        if (!s.customer || !s.cart.length || !s.branchId) {
            this.notification.add(_t("Select a customer, a branch and add items."), { type: "warning" });
            return;
        }
        if (this.needsOverride && !s.overrideReason.trim()) {
            this.notification.add(_t("A reason is mandatory to override the routed branch."), {
                type: "warning",
            });
            return;
        }
        let scheduled = false;
        if (s.isScheduled) {
            if (!s.scheduledAt) {
                this.notification.add(_t("Choose the scheduled date and time."), { type: "warning" });
                return;
            }
            scheduled = serializeDateTime(DateTime.fromISO(s.scheduledAt));
        }
        s.busy = true;
        try {
            const res = await this.rpc("console_create_order", [
                {
                    partner_id: s.customer.id,
                    phone: s.customer.phone,
                    order_type: s.orderType,
                    delivery_partner_id: s.orderType === "delivery" ? s.addressId : false,
                    branch_id: s.branchId,
                    suggested_branch_id: s.suggestedBranchId || s.branchId,
                    override_reason: this.needsOverride ? s.overrideReason : "",
                    payment_method_id: s.paymentMethodId || false,
                    internal_note: s.internalNote,
                    customer_note: s.customerNote,
                    is_scheduled: s.isScheduled,
                    scheduled_datetime: scheduled,
                    call_id: s.callId || false,
                    latitude: s.latitude,
                    longitude: s.longitude,
                    route_note: s.routeNote,
                    delivery_fee: s.orderType === "delivery" ? s.deliveryFee : 0,
                    lines: s.cart.map((l) => ({
                        product_id: l.product_id,
                        qty: l.qty,
                        note: l.note,
                        combos: l.combos || [],
                    })),
                },
            ]);
            this.notification.add(`${_t("Order sent")}: ${res.name} (${res.state_label})`, {
                type: "success",
            });
            this.onOrderUpdate(res);
            s.cart = [];
            s.quote = null;
            s.internalNote = "";
            s.customerNote = "";
            s.isScheduled = false;
            s.scheduledAt = "";
            s.overrideReason = "";
            const refreshed = await this.rpc("console_get_customer", [s.customer.id]);
            s.customer = refreshed;
        } finally {
            s.busy = false;
        }
    }

    // ---------- call, complaints, cancel ----------
    async endCall(outcome) {
        if (this.state.callId) {
            await this.rpcModel(CALL, "console_end_call", [this.state.callId, outcome || false, ""]);
        }
        this.resetAll();
    }
    resetAll() {
        const s = this.state;
        s.customer = null;
        s.cart = [];
        s.callId = 0;
        s.term = "";
        s.results = [];
        s.searched = false;
        s.quote = null;
        s.routeNote = "";
        s.suggestedBranchId = 0;
        s.showComplaint = false;
    }
    async submitComplaint() {
        const c = this.state.complaint;
        const res = await this.rpcModel("call.center.complaint", "console_create", [
            { ...c, partner_id: this.state.customer.id, order_id: c.order_id || false },
        ]);
        this.notification.add(`${_t("Complaint logged")}: ${res.name}`, { type: "success" });
        this.state.complaint = { subject: "", severity: "medium", description: "", order_id: 0, type_id: 0 };
        this.state.showComplaint = false;
        this.state.customer = await this.rpc("console_get_customer", [this.state.customer.id]);
    }
    async cancelOrder(order) {
        const act = await this.orm.call(ORDER, "action_cancel", [[order.id]]);
        this.action.doAction(act);
    }
    async retryPush(order) {
        const res = await this.rpc("console_retry_push", [order.id]);
        this.onOrderUpdate(res);
    }
    printReceipt(order) {
        this.action.doAction({
            type: "ir.actions.report",
            report_name: "restaurant_call_center.report_call_center_receipt",
            report_type: "qweb-pdf",
            res_id: order.id,
        });
    }
    openOrder(order) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: ORDER,
            res_id: order.id,
            views: [[false, "form"]],
        });
    }
}

registry.category("actions").add("restaurant_call_center.console", CallCenterConsole);
