# Visual experiments (beta)

A visual experiment changes text, images and styles on a page of your site. You make the changes in the visual editor, on the page itself, with no code.

## 1. Add the tag to your site

A developer adds the Controlvar tag to each page an experiment may change, once for each site. [Visual experiments: the browser script](../sdk/visual.md) says where the tag goes, what the script sends and what it stores.

On a visual experiment's page in Controlvar, **Create a key for your website** gives each of the experiment's sites its tag, with a new website key in it.

## 2. Create the experiment

1. Go to **Experiments → + New Experiment**, choose **Visual**, then **Next**.
2. Type a name and the full address of the page to change.
3. Choose **Create and open the editor**.

Controlvar creates a draft with a control and Variant B at 50% each, and opens the visual editor on your page in a new tab. If your Controlvar server does not accept requests from that site, the step says so. Ask whoever runs Controlvar to add the site to `CORS_ORIGINS`.

## 3. Make the changes on your page

The editor's steps are **Page changes**, **Who can join**, **Split**, **Metrics** and **Start**, in any order.

- **Page changes**: pick an element on the page, then edit its text, replace an image, change a link, change its style or hide it.
- **Who can join**: everyone on the experiment's pages, or visitors who match details such as their device type or campaign.
- **Split**: each variant's share; the shares must add up to 100%.
- **Metrics**: a click you pick on the page, a page someone visits, or an event your site already sends.
- **Start**: a summary of the design, and a link to the experiment's page.

## 4. Review and start

On the experiment's page, **Start** first shows what goes live: where the changes show, how many changes each variant has, who joins, the split and the success metric. Confirm to start the experiment.

A visual experiment has no scheduled start: it starts only from **Start**. Until then, **Open the visual editor** on the experiment's page opens the editor again.

## 5. Read the results

On the results page, the **Breakdowns** tab breaks a visual experiment's results down by the website details the script records, such as device type and browser. Each treatment's reading in a group is at the corrected threshold.
