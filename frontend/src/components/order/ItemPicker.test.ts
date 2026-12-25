// @vitest-environment jsdom

/**
 * The menu has to hold every group the restaurant sells (`D-142`).
 *
 * A flow layout ran three across, which was a number written while looking at a
 * demo with six groups. The user asked the question that broke it: *what about
 * a shop with fifty?* — seventeen rows and a scroll on every order, and a
 * cashier hunting through a scrollbar is the slow till this product replaces.
 *
 * So the count picks the columns. These tests are the arithmetic of that, and
 * the reason they are worth writing is that the failure is invisible in
 * development: six groups look right at any setting.
 */
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";

import ItemPicker from "@/components/order/ItemPicker.vue";
import { useSessionStore } from "@/stores/session";
import type { PosSession } from "@/types/session";

function withTiles(count: number, mode: "flow" | "grid" = "flow") {
  useSessionStore().data = {
    items: [],
    item_groups: [],
    screen_layout: {
      name: "SL-TEST",
      title: "test",
      layout_mode: mode,
      grid_columns: 4,
      grid_rows: 4,
      background_color: null,
      buttons: Array.from({ length: count }, (_, index) => ({
        idx: index + 1,
        button_type: "item_group",
        item_group: `G${index}`,
        item: null,
        goto_screen: null,
        action_type: null,
        col_start: 1,
        col_span: 1,
        row_start: 1,
        row_span: 1,
        display_text: `G${index}`,
        display_text_ar: null,
        image: null,
        bg_color: null,
        text_color: null,
        font_size: null,
      })),
    },
  } as unknown as PosSession;

  return mount(ItemPicker, { props: { orderType: null } });
}

beforeEach(() => setActivePinia(createPinia()));

describe("the size of a tile", () => {
  // jsdom has no layout: that a tile keeps its size is `rpos-tiles` in main.css.
  it.each([1, 6, 50])("lays %i groups on the menu's own tiles, whatever the count", (tiles) => {
    const grid = withTiles(tiles).get(".rpos-tiles");

    expect(grid.findAll("button")).toHaveLength(tiles);
    expect(grid.attributes("style")).toBeUndefined();
  });

  it("takes the size the terminal was given (`D-460`)", async () => {
    const wrapper = withTiles(6);
    const session = useSessionStore();
    session.data = { ...session.data, pos_profile: { rpos_tile_size: "large" } } as unknown as PosSession;
    await wrapper.vm.$nextTick();

    expect(wrapper.find("[data-tile-size=large] .rpos-tiles").exists()).toBe(true);
  });

  it("keeps a drawn grid's columns, and stops each at a tile's width", () => {
    const style = withTiles(8, "grid").get(".rpos-tiles").attributes("style") ?? "";

    expect(style).toContain("repeat(4, minmax(0, calc(var(--tile-width) + 1.5rem)))");
  });
});

/**
 * `D-192` — the tiles carry pictures: the group's or dish's own, from ERPNext's
 * `image` field, and a drawn placeholder where there is none.
 */
describe("the pictures on the menu", () => {
  const groups = [
    {
      name: "Burgers",
      item_group_name: "برغر",
      image: "/files/burgers.png",
      parent_item_group: null,
      default_production_center: null,
    },
    {
      name: "Drinks",
      item_group_name: "مشروبات",
      image: null,
      parent_item_group: null,
      default_production_center: null,
    },
  ];

  function dish(code: string, group: string) {
    return {
      item_code: code,
      item_name: code,
      pos_display_name_ar: null,
      display_name: code,
      item_group: group,
      image: null,
      rate: 10,
      rates: {},
      modifier_groups: [],
    };
  }

  it("draws a group's own picture, and the placeholder for one without", () => {
    useSessionStore().data = {
      items: [dish("B1", "Burgers"), dish("D1", "Drinks")],
      item_groups: groups,
      screen_layout: null,
    } as unknown as PosSession;

    const wrapper = mount(ItemPicker, { props: { orderType: null } });

    const pictures = wrapper.findAll("[data-picture]");
    expect(pictures).toHaveLength(1);
    expect(pictures[0].attributes("src")).toBe("/files/burgers.png");
    expect(wrapper.findAll("[data-placeholder]")).toHaveLength(1);
  });

  /** `D-464` — the way back is outside the grid, so it never scrolls away with the dishes. */
  it("keeps the way out of a group off the scrolling grid, and answers the bottom bar", async () => {
    useSessionStore().data = {
      items: [dish("B1", "Burgers"), dish("D1", "Drinks")],
      item_groups: groups,
      screen_layout: null,
    } as unknown as PosSession;
    const wrapper = mount(ItemPicker, { props: { orderType: null } });
    const tiles = () => wrapper.findAll(".rpos-tiles button").map((tile) => tile.text());

    await wrapper.findAll(".rpos-tiles button")[0].trigger("click");
    expect(tiles()).toEqual([expect.stringContaining("B1")]);

    await wrapper.get("[data-back]").trigger("click");
    expect(tiles()).toEqual(["برغر", "مشروبات"]);
    expect(wrapper.find("[data-back]").exists()).toBe(false);

    await wrapper.findAll(".rpos-tiles button")[1].trigger("click");
    wrapper.vm.home();
    await wrapper.vm.$nextTick();
    expect(tiles()).toEqual(["برغر", "مشروبات"]);
  });

  /**
   * `D-296` — the owner's screen: two buttons on an 8 × 6 grid ran the whole
   * height of the panel, because the rows were sized by the tiles and a tile's
   * picture is as tall as its column is wide. The drawn rows share the height.
   */
  it("divides the panel's height between a drawn grid's rows", () => {
    useSessionStore().data = {
      items: [],
      item_groups: groups,
      screen_layout: {
        name: "SL-GRID",
        title: "grid",
        layout_mode: "grid",
        grid_columns: 8,
        grid_rows: 6,
        background_color: null,
        buttons: [1, 2].map((idx) => ({
          idx,
          button_type: "item_group",
          item_group: "Burgers",
          item: null,
          goto_screen: null,
          action_type: null,
          col_start: idx,
          col_span: 1,
          row_start: 1,
          row_span: 1,
          display_text: null,
          display_text_ar: null,
          image: null,
          bg_color: null,
          text_color: null,
          font_size: null,
        })),
      },
    } as unknown as PosSession;

    const wrapper = mount(ItemPicker, { props: { orderType: null } });
    const style = wrapper.find("[style*='grid-template-columns']").attributes("style");

    expect(style).toContain("grid-template-rows: repeat(6, minmax(min-content, var(--tile-height)))");
  });

  /** `D-465` — the group's colour is a setting, and its dishes carry it. */
  it("draws a group's dishes in the colour its button was given", async () => {
    const wrapper = withTiles(1);
    const session = useSessionStore();
    const layout = session.data!.screen_layout!;
    session.data = {
      ...session.data,
      items: [dish("X1", "G0")],
      screen_layout: { ...layout, buttons: [{ ...layout.buttons[0], bg_color: "#8C2F2A" }] },
    } as unknown as PosSession;
    await wrapper.vm.$nextTick();

    await wrapper.get(".rpos-tiles button").trigger("click");
    expect(wrapper.get(".rpos-tiles button").attributes("style")).toContain("#8C2F2A");
  });

  it("gives a layout button its group's picture, and its colour to the strip", () => {
    useSessionStore().data = {
      items: [],
      item_groups: groups,
      screen_layout: {
        name: "SL-TEST",
        title: "test",
        layout_mode: "flow",
        grid_columns: 4,
        grid_rows: 4,
        background_color: null,
        buttons: [
          {
            idx: 1,
            button_type: "item_group",
            item_group: "Burgers",
            item: null,
            goto_screen: null,
            action_type: null,
            col_start: 1,
            col_span: 1,
            row_start: 1,
            row_span: 1,
            display_text: null,
            display_text_ar: null,
            image: null,
            bg_color: "rgb(139, 44, 44)",
            text_color: "rgb(255, 255, 255)",
            font_size: null,
          },
        ],
      },
    } as unknown as PosSession;

    const wrapper = mount(ItemPicker, { props: { orderType: null } });

    expect(wrapper.find("[data-picture]").attributes("src")).toBe("/files/burgers.png");
    expect(wrapper.find("[data-accent]").attributes("style")).toContain("rgb(139, 44, 44)");
    // White text was chosen for a coloured fill; on a white tile it would vanish.
    expect(wrapper.html()).not.toContain("color: rgb(255, 255, 255)");
    // The group's own name, not its record id, when the button carries no text.
    expect(wrapper.text()).toContain("برغر");
  });
});
