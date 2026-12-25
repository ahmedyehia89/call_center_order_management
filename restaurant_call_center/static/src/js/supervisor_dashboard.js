import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { dashboardLabels } from "./labels";

export class CallCenterDashboard extends Component {
    static template = "restaurant_call_center.Dashboard";
    props = useProps({ ...standardActionServiceProps });

    setup() {
        this.labels = dashboardLabels();
        this.orm = useService("orm");
        this.state = proxy({ days: 30, data: null });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.data = await this.orm.call("call.center.call", "get_dashboard_data", [this.state.days]);
    }

    async onDays(ev) {
        this.state.days = parseInt(ev.target.value);
        await this.load();
    }
}

registry.category("actions").add("restaurant_call_center.dashboard", CallCenterDashboard);
