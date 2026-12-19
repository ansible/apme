import { createDefaultApmeApiAdapter } from "@apme/client";
import { render, screen, within } from "@testing-library/react";
import { ApmeHealth } from "../plugins/backstage-apme/src/components/ApmeHealth";

it.each(["ok", "degraded"])(
  "shows all component rows when Abbenay is down and Galaxy Proxy is %s",
  async (galaxyStatus) => {
    const fetch = vi.fn(async () =>
      Response.json({
        status: "degraded",
        database: "ok",
        database_type: "PostgreSQL",
        components: [
          { name: "Engine", address: "127.0.0.1:50051", status: "ok" },
          {
            name: "Galaxy Proxy",
            address: "http://127.0.0.1:8765",
            status: galaxyStatus,
          },
          {
            name: "Abbenay AI",
            address: "unix:///abbenay.sock",
            status: "unavailable",
          },
        ],
      }),
    );

    render(<ApmeHealth adapter={createDefaultApmeApiAdapter({ fetch })} />);

    const table = await screen.findByRole("grid", {
      name: "APME system health",
    });
    const expectedStatuses = {
      Gateway: "degraded",
      Database: "ok",
      Engine: "ok",
      "Galaxy Proxy": galaxyStatus,
      "Abbenay AI": "unavailable",
    };
    for (const [name, status] of Object.entries(expectedStatuses)) {
      const row = await within(table).findByRole("row", { name });
      expect(within(row).getByRole("gridcell", { name: status })).toBeTruthy();
    }
  },
);
