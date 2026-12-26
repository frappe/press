Hi{% if customer_name %} {{ customer_name | e }}{% endif %},

{% if breaches %}
An attacker {{ "reached" if confirmed else "may have accessed" }} your site **{{ site | e }}** on {{ incident_date }}{% if secrets_read %} and read passwords and API secrets saved in it{% endif %}.{% if steps %} Please follow the steps below as soon as possible.{% endif %}
{% else %}
An attacker got into Frappe Cloud on {{ incident_date }}. We found no activity aimed at your site **{{ site | e }}** in particular, but the attacker scanned site databases across our regions.{% if steps %} Please follow the steps below as soon as possible.{% endif %}
{% endif %}

{% if breaches %}
**What happened (times in {{ timezone }})**

{% for breach in breaches -%}
- {% if breach.seen_at %}**{{ breach.seen_at }}:** {% endif %}{{ breach.explanation }}
{% endfor %}

{% if last_seen %}
The last activity we saw from the attacker on your site was on {{ last_seen }}.
{% endif %}

{% if not confirmed %}
This is what our logs suggest. We cannot confirm every item.
{% endif %}
{% endif %}

{% if breaches %}Our logs do not show the content of requests, so we cannot tell you exactly which secrets the attacker read. {% endif %}Please treat every password and secret saved in your site as stolen.

{% if actions %}
**What we have done**

{% for action in actions -%}
- {{ action }}
{% endfor %}
{% endif %}

{% if steps %}
**What you need to do**

{% for step in steps -%}
{{ loop.index }}. {{ step }}
{% endfor %}

Detailed steps are on our incident page: <{{ incident_page }}>
{% else %}
Thank you for completing every step on our incident page: <{{ incident_page }}>
{% endif %}

**Please reply to confirm:**

- that you received this email{% if steps %}, and when you have completed these steps{% endif %}
- if you noticed anything unusual on your site or with your providers since 23 December

If you need help with any step, reply here, reach out to [support.frappe.io](https://support.frappe.io) or mail [security@frappe.io](mailto:security@frappe.io). We are sorry for the concern and extra work this causes.

---

Regards,

**{{ sender_name | e }}**
[{{ sender_email | e }}](mailto:{{ sender_email | e }})
Frappe
