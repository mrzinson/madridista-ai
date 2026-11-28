# Meta Graph API Token Guide for Madridista AI

A step-by-step, non-expert guide to setting up your Facebook Page tokens safely and correctly.

---

## 1. Prerequisites
- A Facebook account that is an **Admin** of your target Facebook Page (e.g., 'Madridista AI').
- Access to [Meta for Developers](https://developers.facebook.com/).

---

## 2. Step 1: Create a Meta App
1. Go to [developers.facebook.com](https://developers.facebook.com/) and click **My Apps** > **Create App**.
2. Select **Other** as the use case and click **Next**.
3. Select **Business** as the app type and click **Next**.
4. Enter an App Name (e.g. `Madridista AI Publisher`) and your contact email.
5. Click **Create App**.

---

## 3. Step 2: Add Required Permissions in Graph API Explorer
1. Navigate to **Tools** > **Graph API Explorer** ([developers.facebook.com/tools/explorer](https://developers.facebook.com/tools/explorer)).
2. In the top right, select your newly created Meta App under **Meta App**.
3. Under **User or Page**, select **User Token**.
4. In the **Permissions** dropdown, add the following required Page permissions:
   - `pages_manage_posts` (allows publishing feed posts and photos)
   - `pages_read_engagement` (allows reading post likes and basic insights)
   - `pages_manage_engagement` (allows posting replies to comments)
   - `pages_show_list` (allows listing your managed pages)
   - `pages_read_user_engagement` (allows reading comments left by fans)
5. Click **Generate Access Token**.
6. A Facebook authorization popup will appear. Check your Page and approve all requested permissions.

---

## 4. Step 3: Get a Long-Lived Page Access Token
Short-lived tokens expire in ~1 to 2 hours. We need a token that lasts indefinitely for server operation.

### A. Exchange for a Long-Lived User Token
Run this HTTP GET request in your terminal or browser (replace the placeholders):
```bash
curl -i -X GET "https://graph.facebook.com/v21.0/oauth/access_token?\
grant_type=fb_exchange_token&\
client_id=YOUR_META_APP_ID&\
client_secret=YOUR_META_APP_SECRET&\
fb_exchange_token=YOUR_SHORT_LIVED_USER_TOKEN"
```
You will receive a JSON response with an `access_token` that is valid for 60 days.

### B. Retrieve the Permanent Page Access Token
With your 60-day user token, query your managed pages:
```bash
curl -i -X GET "https://graph.facebook.com/v21.0/me/accounts?access_token=YOUR_60_DAY_USER_TOKEN"
```
The response will list your Pages:
```json
{
  "data": [
    {
      "id": "123456789012345",
      "name": "Madridista AI",
      "access_token": "EAAB...",
      "tasks": ["ANALYZE", "ADVERTISE", "MODERATE", "CREATE_CONTENT", "MANAGE"]
    }
  ]
}
```
- Copy the `"id"` value: this is your `FB_PAGE_ID`.
- Copy the `"access_token"` value: this is your **`FB_PAGE_ACCESS_TOKEN`**.
  *(Because it was generated from a long-lived user token, Page tokens obtained this way do NOT expire as long as your app and page roles remain active!)*

---

## 5. Step 4: Verify Your Token in Debugger
1. Go to the [Access Token Debugger](https://developers.facebook.com/tools/debug/accesstoken/).
2. Paste your `FB_PAGE_ACCESS_TOKEN` and click **Debug**.
3. Confirm:
   - **Type**: `Page`
   - **Expires**: `Never`
   - **Scopes**: Contains `pages_manage_posts`, `pages_manage_engagement`, `pages_read_engagement`, `pages_read_user_engagement`.

---

## 6. Step 5: Save in `.env`
Put these values directly into your `.env` file:
```env
FB_PAGE_ID=123456789012345
FB_PAGE_ACCESS_TOKEN=EAAB...
FB_APP_ID=YOUR_APP_ID
FB_APP_SECRET=YOUR_APP_SECRET
FB_GRAPH_VERSION=v21.0
```
Keep `DRY_RUN=true` enabled until you have completed full end-to-end testing!
