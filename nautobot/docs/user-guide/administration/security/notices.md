# Nautobot Security Notices

As a part of the Nautobot development team's commitment to security, we maintain the below historical list of security issues which have been fixed and disclosed. Note that this list **only** includes issues in Nautobot itself; while we frequently update our library dependencies to keep them up-to-date and free of known security issues therein, any reported issues in such libraries, and the corresponding updates to Nautobot's specified dependencies, are out of scope for this document.

<!-- pyml disable-num-lines 2000 proper-names -->
## GHSA-48v6-mxrv-mg88

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>December 21, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with permission to add or change Metadata Type records could set a metadata type's name to content that was inserted without escaping into the help text of the Object Metadata value field. Script in the name would run in the browser of any user who opened the Object Metadata form and selected that metadata type, enabling a stored cross-site scripting (XSS) attack.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-48v6-mxrv-mg88">GHSA-48v6-mxrv-mg88</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;3.2.0, &lt;3.3.1</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>3.3.1 (<a href="https://github.com/nautobot/nautobot/commit/43fca99264aaa00a1ea34ffaa467760464aa5246">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-qvwj-3r39-6gv2

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>December 21, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with permission to add or change Object Metadata records could store a URL-type metadata value whose URL scheme executes script, by writing it through the REST API, which did not apply the URL scheme allow-list enforced by the web UI form. The value was rendered as a link on the object's metadata views, so script would run in the browser of any user who clicked it, enabling a stored cross-site scripting (XSS) attack.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-qvwj-3r39-6gv2">GHSA-qvwj-3r39-6gv2</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;3.2.0, &lt;3.3.1</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>3.3.1 (<a href="https://github.com/nautobot/nautobot/commit/43fca99264aaa00a1ea34ffaa467760464aa5246">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-gm4p-rj53-r7qg

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>December 21, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with permission to change objects that have a URL-type custom field could store a value whose URL scheme executes script, by writing it through the REST API, which did not apply the URL scheme allow-list enforced by the web UI form. The value was rendered as a link on object detail pages and list tables, so script would run in the browser of any user who clicked it, enabling a stored cross-site scripting (XSS) attack.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-gm4p-rj53-r7qg">GHSA-gm4p-rj53-r7qg</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.49</li>
        <li>&ge;3.0.0, &lt;3.3.1</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.49 (<a href="https://github.com/nautobot/nautobot/commit/466b47009e50fd70b341bb55d043613116a7db96">patch</a>)</li>
        <li>3.3.1 (<a href="https://github.com/nautobot/nautobot/commit/43fca99264aaa00a1ea34ffaa467760464aa5246">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-3xc2-mjcm-cm8f

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>December 21, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>An information-disclosure vulnerability in the Jinja2 template sandbox's handling of query methods. It is an incomplete fix for GHSA-546w-cg72-vf5w. A user-authored template can still filter on a sensitive field through query methods that take their lookups in forms the earlier fix did not check, to infer the REST API token keys and password hashes of other users, including administrators, so this is an account-takeover path from a low-privileged account.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-3xc2-mjcm-cm8f">GHSA-3xc2-mjcm-cm8f</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.49</li>
        <li>&ge;3.0.0, &lt;3.3.1</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.49 (<a href="https://github.com/nautobot/nautobot/commit/f1b4fea60ade5b58b50aba1973b25e1bdc1f9e2d">patch</a>)</li>
        <li>3.3.1 (<a href="https://github.com/nautobot/nautobot/commit/98739097e9d79532c5092a8ca3a6c51f90864a21">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-cvgw-xvrj-67m9

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>December 21, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot's Jinja2 template sandbox allowed user-authored templates to call the password methods of user objects. A template author can test password guesses against the accounts of other users, including administrators, without login rate limiting, lockout or failed-login logging, which is an account-takeover path from a low-privileged account wherever a password can be guessed.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-cvgw-xvrj-67m9">GHSA-cvgw-xvrj-67m9</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.49</li>
        <li>&ge;3.0.0, &lt;3.3.1</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.49 (<a href="https://github.com/nautobot/nautobot/commit/f1b4fea60ade5b58b50aba1973b25e1bdc1f9e2d">patch</a>)</li>
        <li>3.3.1 (<a href="https://github.com/nautobot/nautobot/commit/98739097e9d79532c5092a8ca3a6c51f90864a21">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-37vj-hj5p-776g

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>December 21, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>An information-disclosure vulnerability in Nautobot's Jinja2 template sandbox, which did not protect the records that Nautobot's single sign-on (SSO) integration stores for each user. A user-authored template can display the OAuth2 or OpenID Connect access, refresh and ID tokens of other users, including administrators, which may grant access to the identity provider and other services as those users.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-hj5p-776g">GHSA-37vj-hj5p-776g</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.49</li>
        <li>&ge;3.0.0, &lt;3.3.1</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.49 (<a href="https://github.com/nautobot/nautobot/commit/f1b4fea60ade5b58b50aba1973b25e1bdc1f9e2d">patch</a>)</li>
        <li>3.3.1 (<a href="https://github.com/nautobot/nautobot/commit/98739097e9d79532c5092a8ca3a6c51f90864a21">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-v8x2-8vhg-5vc3

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>November 23, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user able to commit to a Git repository that Nautobot syncs could add a symbolic link pointing outside the repository, causing the Nautobot worker to read a file from its local filesystem during sync and store that file's contents in records such as Export Templates or Config Contexts, where users with view access to those records could read them.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-v8x2-8vhg-5vc3">GHSA-v8x2-8vhg-5vc3</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.47</li>
        <li>&ge;3.0.0, &lt;3.2.10</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.47 (<a href="https://github.com/nautobot/nautobot/commit/40eb7ee0176111c00d30d985616976257a6ac234">patch</a>)</li>
        <li>3.2.10 (<a href="https://github.com/nautobot/nautobot/commit/94c59b0a7211070c75f2ade957d20693035b93d1">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-gfqr-fp2c-h495

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>November 23, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with permission to add or change Custom Link records could set a link's target URL to one that executes script, which would run in the browser of any user who clicked that link on an object's detail page, enabling a stored cross-site scripting (XSS) attack.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-gfqr-fp2c-h495">GHSA-gfqr-fp2c-h495</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.47</li>
        <li>&ge;3.0.0, &lt;3.2.10</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.47 (<a href="https://github.com/nautobot/nautobot/commit/08e808b818aea6e16117bf59025706af4aefdf4b">patch</a>)</li>
        <li>3.2.10 (<a href="https://github.com/nautobot/nautobot/commit/bda04c962474bc45ce112171d29873d84dde6700">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-f79c-pvw4-9rw3

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>November 23, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Missing permissions enforcement on the REST API <code>/api/dcim/connected-device/</code> endpoint. A user granted view permission on an interface through a constrained <code>ObjectPermission</code> received the full serialized detail of the device cabled to that interface, including devices outside their permitted scope.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-f79c-pvw4-9rw3">GHSA-f79c-pvw4-9rw3</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.47</li>
        <li>&ge;3.0.0, &lt;3.2.10</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.47 (<a href="https://github.com/nautobot/nautobot/commit/99f519c98b3777eb931fbf4d9e55c010211f083d">patch</a>)</li>
        <li>3.2.10 (<a href="https://github.com/nautobot/nautobot/commit/798cf2e9684dc260d8a46f8fe81d05866c814720">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-546w-cg72-vf5w

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>November 9, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>An information-disclosure vulnerability in the Jinja2 template sandbox's handling of queryset filtering. It is an incomplete fix for GHSA-8f2w-54mq-66gg and GHSA-5q66-3x3p-rxmh. A user-authored template can filter on a sensitive field to infer the REST API token keys and password hashes of other users, including administrators, even with <code>STRICT_SENSITIVE_FIELDS</code> enabled, so this is an account-takeover path from a low-privileged account.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-546w-cg72-vf5w">GHSA-546w-cg72-vf5w</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.46</li>
        <li>&ge;3.0.0, &lt;3.2.9</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.46 (<a href="https://github.com/nautobot/nautobot/commit/d318a3f3cf60766b93a219bf1d4d61a9f291cbd9">patch</a>)</li>
        <li>3.2.9 (<a href="https://github.com/nautobot/nautobot/commit/bc26571e4de0fa75545a0650091d7875ab4c5ee9">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-w2v9-g37h-x98j

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>November 9, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>An information-disclosure vulnerability in Nautobot's Jinja2 template sandbox, where template filters and model or field methods that look up an attribute by name were not subject to the <code>sensitive_fields</code> control. It is an incomplete fix for GHSA-8f2w-54mq-66gg and GHSA-5q66-3x3p-rxmh. A user-authored template can use them to display the REST API token keys and password hashes of other users, including administrators, so this is an account-takeover path from a low-privileged account.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-w2v9-g37h-x98j">GHSA-w2v9-g37h-x98j</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.46</li>
        <li>&ge;3.0.0, &lt;3.2.9</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.46 (<a href="https://github.com/nautobot/nautobot/commit/d318a3f3cf60766b93a219bf1d4d61a9f291cbd9">patch</a>)</li>
        <li>3.2.9 (<a href="https://github.com/nautobot/nautobot/commit/bc26571e4de0fa75545a0650091d7875ab4c5ee9">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-h3qx-qrj8-q6wf

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>November 9, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>The "Export Object List" system Job checked API tokens (<code>users.token</code>) only against standard object permissions. Nautobot's UI and REST API always limit a user to their own tokens, but this Job had no such restriction. A user who could run the Job and had unrestricted permission to view tokens (such as a superuser account) could therefore export other users' tokens, including their full keys, and then use those keys to authenticate to the REST API as those users.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-h3qx-qrj8-q6wf">GHSA-h3qx-qrj8-q6wf</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.46</li>
        <li>&ge;3.0.0, &lt;3.2.9</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.46 (<a href="https://github.com/nautobot/nautobot/commit/aa231b21cc31ea6ef3c59c786a38f9e599ff9e52">patch</a>)</li>
        <li>3.2.9 (<a href="https://github.com/nautobot/nautobot/commit/0f2f645b443f09c9e312423db677f35866d2cf57">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-mqq2-g399-v4mp

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with access to add or change Required Validation Rule records could inject malicious content into a rule's custom error message, which would be rendered into other object forms, enabling a stored cross-site scripting (XSS) attack.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-mqq2-g399-v4mp">GHSA-mqq2-g399-v4mp</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;3.0.0, &lt;3.2.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>3.2.8 (<a href="https://github.com/nautobot/nautobot/commit/704feea63289d162c10b6b2dc23866adea1c424a">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-37vj-5gff-ww9c

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>In a REST API POST/PATCH/PUT request, or a row of the Import Objects system Job, a related object can be identified by a dictionary of attributes, for example <code>"rack": {"name": "R1"}</code>. When evaluating this dictionary, Nautobot did not apply sufficient restrictions to the potential structure of this dictionary, allowing a crafted request to verify the existence or nonexistence of nested related objects matching the specified data.
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-37vj-5gff-ww9c">GHSA-37vj-5gff-ww9c</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.45</li>
        <li>&ge;3.0.0, &lt;3.2.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.45 (<a href="https://github.com/nautobot/nautobot/commit/d400577b0603de9634c4943819b0d52cc9eb4d5d">patch</a>)</li>
        <li>3.2.8 (<a href="https://github.com/nautobot/nautobot/commit/f739f4d96d41297e362cd4ca0cdc4dcecd1d93d4">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-rg7h-q6c5-hr4h

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>When creating or updating an object via the REST API or the Import Objects Job, the permissions check for <code>view</code> permissions on referenced related objects did not run for references to <code>User</code> and <code>Group</code> objects.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-rg7h-q6c5-hr4h">GHSA-rg7h-q6c5-hr4h</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.45</li>
        <li>&ge;3.0.0, &lt;3.2.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.45 (<a href="https://github.com/nautobot/nautobot/commit/d400577b0603de9634c4943819b0d52cc9eb4d5d">patch</a>)</li>
        <li>3.2.8 (<a href="https://github.com/nautobot/nautobot/commit/f739f4d96d41297e362cd4ca0cdc4dcecd1d93d4">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-5qqh-654x-4g4q

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with access to add or change Device Type or Software Version records could inject malicious content into a device type's model name or a software version's alias or version string, which would be rendered unescaped in the software image summary on the Device, Virtual Machine and Inventory Item create and edit forms, enabling a stored cross-site scripting (XSS) attack.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-5qqh-654x-4g4q">GHSA-5qqh-654x-4g4q</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;2.2.0, &lt;2.4.45</li>
        <li>&ge;3.0.0, &lt;3.2.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.45 (<a href="https://github.com/nautobot/nautobot/commit/39cdda210250c2c744f1fbd6ddd444aa82ba4243">patch</a>)</li>
        <li>3.2.8 (<a href="https://github.com/nautobot/nautobot/commit/5b8e9232f1a3b1609ddacb937e8b411038a92bca">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-mw4m-fgfr-qc98

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Job execution paths that take an object(s) chosen by the user didn't check whether the user had permission to view the specified object(s) before passing the object(s) to the requested <code>Job</code> or <code>JobButtonReceiver</code>.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-mw4m-fgfr-qc98">GHSA-mw4m-fgfr-qc98</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.45</li>
        <li>&ge;3.0.0, &lt;3.2.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.45 (<a href="https://github.com/nautobot/nautobot/commit/d400577b0603de9634c4943819b0d52cc9eb4d5d">patch</a>)</li>
        <li>3.2.8 (<a href="https://github.com/nautobot/nautobot/commit/f739f4d96d41297e362cd4ca0cdc4dcecd1d93d4">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-hjmc-4p4r-6fhx

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user permitted to create objects of one type, and permitted to run the Import Objects job, could use the job to create objects and link them to related objects they can't view, for example assigning a new device to a tenant or location outside their permissions. They could also learn whether a given related object exists from whether the job succeeds.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-hjmc-4p4r-6fhx">GHSA-hjmc-4p4r-6fhx</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.45</li>
        <li>&ge;3.0.0, &lt;3.2.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.45 (<a href="https://github.com/nautobot/nautobot/commit/d400577b0603de9634c4943819b0d52cc9eb4d5d">patch</a>)</li>
        <li>3.2.8 (<a href="https://github.com/nautobot/nautobot/commit/f739f4d96d41297e362cd4ca0cdc4dcecd1d93d4">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-gpjq-54xp-rrj5

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with access to add or change Custom Field or Custom Field Choice records could inject malicious content into a custom field's label or choice values, which would be rendered unescaped on the Import Objects page, enabling a stored cross-site scripting (XSS) attack.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-gpjq-54xp-rrj5">GHSA-gpjq-54xp-rrj5</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;2.2.0, &lt;2.4.45</li>
        <li>&ge;3.0.0, &lt;3.2.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.45 (<a href="https://github.com/nautobot/nautobot/commit/f1ff10f6452b5e38e56a46ba902567e8ac0bf64b">patch</a>)</li>
        <li>3.2.8 (<a href="https://github.com/nautobot/nautobot/commit/2c5aabeb120896da5d5294a849fc4590fc4edfb2">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-w9cw-3w8f-phq4

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 13, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>When a Nautobot <code>RegularExpressionValidationRule</code> enables <code>context_processing</code>, its pattern is first rendered as a Jinja2 template with the object being validated in scope. Values submitted on the request under validation are therefore interpolated into the regular expression before it is compiled, which means a user can influence the structure of the pattern rather than only the string tested against it.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-w9cw-3w8f-phq4">GHSA-w9cw-3w8f-phq4</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;3.0.0, &lt;3.2.7</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>3.2.7 (<a href="https://github.com/nautobot/nautobot/commit/82b6d102cb880c59a6236e9bec94f36ac43d14c7">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-8894-x54w-hhpm

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 13, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot's data validation engine evaluates a <code>RegularExpressionValidationRule</code> against submitted values using Python's standard <code>re</code> module, which places no bound on backtracking. If a rule's pattern is one that exhibits catastrophic backtracking, a submitted value that fails to match can consume worker time without bound.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-8894-x54w-hhpm">GHSA-8894-x54w-hhpm</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;3.0.0, &lt;3.2.7</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>3.2.7 (<a href="https://github.com/nautobot/nautobot/commit/82b6d102cb880c59a6236e9bec94f36ac43d14c7">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-gffr-x2x7-7fgh

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 13, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot evaluates a custom field's <code>validation_regex</code> against submitted values using Python's standard <code>re</code> module, which places no bound on backtracking. If a custom field is configured with a pattern that exhibits catastrophic backtracking, a submitted value that fails to match can consume worker time without bound.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-gffr-x2x7-7fgh">GHSA-gffr-x2x7-7fgh</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.44</li>
        <li>&ge;3.0.0, &lt;3.2.7</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.44 (<a href="https://github.com/nautobot/nautobot/commit/24ead05fd570d220984643a099e78695a04df844">patch</a>)</li>
        <li>3.2.7 (<a href="https://github.com/nautobot/nautobot/commit/82b6d102cb880c59a6236e9bec94f36ac43d14c7">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-5q66-3x3p-rxmh

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 13, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>An information-disclosure vulnerability in Nautobot's handling of user-authored Jinja2 templates. It is an incomplete fix for GHSA-8f2w-54mq-66gg. The disclosed values are REST API token keys and user password hashes belonging to other users, including administrators. A disclosed API token grants the full REST API privileges of the user it belongs to, so this is an account-takeover path from a low-privileged account.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-5q66-3x3p-rxmh">GHSA-5q66-3x3p-rxmh</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.44</li>
        <li>&ge;3.0.0, &lt;3.2.7</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.44 (<a href="https://github.com/nautobot/nautobot/commit/bc38b5e82d6391c3e40f2b143d2e6cce7c545525">patch</a>)</li>
        <li>3.2.7 (<a href="https://github.com/nautobot/nautobot/commit/35dc20e4d47304ec346a0d8f20a9f6478718f12b">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-9fgc-m542-2g84

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 13, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A Jinja2 template sandbox escape. An authenticated user with any template-authoring permission can make template rendering run arbitrary read queries against the database.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-9fgc-m542-2g84">GHSA-9fgc-m542-2g84</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.44</li>
        <li>&ge;3.0.0, &lt;3.2.7</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.44 (<a href="https://github.com/nautobot/nautobot/commit/bc38b5e82d6391c3e40f2b143d2e6cce7c545525">patch</a>)</li>
        <li>3.2.7 (<a href="https://github.com/nautobot/nautobot/commit/35dc20e4d47304ec346a0d8f20a9f6478718f12b">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-m6h7-g92h-9p44

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>September 28, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Missing permissions enforcement on the REST API <code>/trace/</code> and <code>/paths/</code> endpoints for various cable-termination models. A user granted view permission on a cable termination through a constrained <code>ObjectPermission</code> received the full serialized detail of every other termination and cable along that cable path, including objects on devices outside their permitted scope.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-m6h7-g92h-9p44">GHSA-m6h7-g92h-9p44</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.43</li>
        <li>&ge;3.0.0, &lt;3.2.6</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.43 (<a href="https://github.com/nautobot/nautobot/commit/406ec35a23ebe929df61172d5147f7cef102d3e5">patch</a>)</li>
        <li>3.2.6 (<a href="https://github.com/nautobot/nautobot/commit/3bca201bf8a7f33be1cf792110e46e720bfaf38c">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-2v7j-x3g6-qj94

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>September 14, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>An incomplete fix for GHSA-p99c-c9qx-34fw leaves Nautobot's Jinja2 template sandbox escapable, allowing a low-privileged authenticated user to read any row and column in the Nautobot database, bypassing object permissions.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-2v7j-x3g6-qj94">GHSA-2v7j-x3g6-qj94</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.42</li>
        <li>&ge;3.0.0, &lt;3.2.5</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.42 (<a href="https://github.com/nautobot/nautobot/commit/85999650fce53a4c4f3806e80643f2f617cd933d">patch</a>)</li>
        <li>3.2.5 (<a href="https://github.com/nautobot/nautobot/commit/b62ff3e71adf9fc9ca23d9a142d2e8e823ead2ea">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-8f2w-54mq-66gg

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>September 14, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A low-privileged authenticated user can harvest the cleartext REST API token of any other user, including a superuser, without ever holding permission on tokens, users, or secrets. The same mechanism discloses each affected user's password hash.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-8f2w-54mq-66gg">GHSA-8f2w-54mq-66gg</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.42</li>
        <li>&ge;3.0.0, &lt;3.2.5</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.42 (<a href="https://github.com/nautobot/nautobot/commit/85999650fce53a4c4f3806e80643f2f617cd933d">patch</a>)</li>
        <li>3.2.5 (<a href="https://github.com/nautobot/nautobot/commit/b62ff3e71adf9fc9ca23d9a142d2e8e823ead2ea">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-x69f-q4wj-vx72

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>August 17, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot's legacy "connections" REST API endpoints (<code>/api/dcim/console-connections/</code>, <code>/api/dcim/power-connections/</code>, and, on 2.4.x only, <code>/api/dcim/interface-connections/</code>) were implemented as plain Django REST Framework viewsets and so never applied object-level permission constraints to their querysets. Model-level permissions were still enforced, but a user granted view permissions on ConsolePort, PowerPort, or Interface records through a constrained ObjectPermission would receive every connected console port, power port, or interface in the system, in full serialized detail, rather than only the objects within their permitted scope. The corresponding UI views were not affected.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-x69f-q4wj-vx72">GHSA-x69f-q4wj-vx72</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.40</li>
        <li>&ge;3.0.0, &lt;3.2.3</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.40 (<a href="https://github.com/nautobot/nautobot/commit/c307c08578ad900d29b1c4cf4a11a2809b4e74b3">patch</a>)</li>
        <li>3.2.3 (<a href="https://github.com/nautobot/nautobot/commit/b1f10f6201224c9f6aad3f0366e1f9697fb1e99b">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-h8rv-c7c8-cvmx

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>July 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot's REST API "depth" query parameter allows data traversal from an initial root object or objects to other related objects. While user "view" object permissions were correctly enforced for the root object(s), traversal to related objects was missing similar permissions enforcement. Therefore, a user with limited permissions to view a specific object or class of objects could potentially view the details of other objects beyond the scope of their granted permissions.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-h8rv-c7c8-cvmx">GHSA-h8rv-c7c8-cvmx</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.38</li>
        <li>&ge;3.0.0, &lt;3.2.0</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.38 (<a href="https://github.com/nautobot/nautobot/commit/ebe90c5f171ce0b6956c13972717a4b608d99923">patch</a>)</li>
        <li>3.2.0 (<a href="https://github.com/nautobot/nautobot/commit/05104dff0206bca429db384e6eab7f57f4ed6991">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-qr7c-g3j2-hw5q

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>July 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot gates Job execution behind the <code>run_job</code> permission, but the Job Hook dispatch path never checked it. A user with permission to manage Job Hooks (but without run permission) could point a hook at any JobHookReceiver and trigger it by editing a matching object, running the JobHookReceiver code on the worker where they would be disallowed from running equivalent Job code.
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-qr7c-g3j2-hw5q">GHSA-qr7c-g3j2-hw5q</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.38</li>
        <li>&ge;3.0.0, &lt;3.2.0</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.38 (<a href="https://github.com/nautobot/nautobot/commit/1daea48586bb90ea52dda28218761e57aa6ed65e">patch</a>)</li>
        <li>3.2.0 (<a href="https://github.com/nautobot/nautobot/commit/590888d3fc95123f5f23538adbe3cba04b9dae0e">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-p99c-c9qx-34fw

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>July 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot renders various user-configurable templates in Jinja2's <code>SandboxedEnvironment</code>. While the sandbox blocked Python's usual escape techniques, it did not, by default, prevent a template from traversing the object relational mapper (ORM) from an ordinary model object down to lower-level database interfaces. By chaining together attributes and methods that are individually legitimate, a template author could reach an interface capable of issuing arbitrary database queries, and can similarly pivot to objects other than the one being rendered.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-p99c-c9qx-34fw">GHSA-p99c-c9qx-34fw</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.38</li>
        <li>&ge;3.0.0, &lt;3.2.0</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.38 (<a href="https://github.com/nautobot/nautobot/commit/dc8761e206ea982efea76479575e2ba9b5715ff4">patch</a>)</li>
        <li>3.2.0 (<a href="https://github.com/nautobot/nautobot/commit/55c341593b731d3a134422657d39ff755836a913">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-mfwj-pjgx-22v2

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>July 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot's GraphQL implementation enforced object permissions at the root of the query, but failed to enforce permissions when traversing the object graph into other related models. As a result, users with access to some models but not others could use a crafted GraphQL query to retrieve fields from models they were not intended to be able to access.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-mfwj-pjgx-22v2">GHSA-mfwj-pjgx-22v2</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.38</li>
        <li>&ge;3.0.0, &lt;3.2.0</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.38 (<a href="https://github.com/nautobot/nautobot/commit/52a17d8e4806b909d5de9f0a121c92c2bbc6d719">patch</a>)</li>
        <li>3.2.0 (<a href="https://github.com/nautobot/nautobot/commit/a05eb7d0c939dd4205aca839955e4b3ee5f32af4">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-6jmc-h6f2-46j4

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>July 27, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot rendered user-supplied Jinja2 templates without restricting which Django settings a template may read, and it injected the entire Django <code>settings</code> object into the template context. As a result, any authenticated user who can render a template could read arbitrary values from Django settings.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-6jmc-h6f2-46j4">GHSA-6jmc-h6f2-46j4</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.38</li>
        <li>&ge;3.0.0, &lt;3.2.0</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.38 (<a href="https://github.com/nautobot/nautobot/commit/afa5c09e603dee3934853fcac1464293b566364c">patch</a>)</li>
        <li>3.2.0 (<a href="https://github.com/nautobot/nautobot/commit/0b073599210249843a44f30a6c939331007196df">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-q4c5-2j6f-r476

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>July 17, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with permissions to add ApprovalWorkflowStageResponse records could use the REST API to forge approval responses for jobs and other data that they should not otherwise be able to approve.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-q4c5-2j6f-r476">GHSA-q4c5-2j6f-r476</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;3.0.0, &lt;3.1.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>3.1.8 (<a href="https://github.com/nautobot/nautobot/commit/8682707d0391cbfd7694e3276127b78dc9cf29d8">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## GHSA-56v6-2fhr-wxgq

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>July 17, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with access to add or change Relationship or Module Family records could inject malicious content into these records, which would be rendered into other forms, enabling a stored cross-site scripting (XSS) attack.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-56v6-2fhr-wxgq">GHSA-56v6-2fhr-wxgq</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.37</li>
        <li>&ge;3.0.0, &lt;3.1.8</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.37 (<a href="https://github.com/nautobot/nautobot/commit/f8a62466f3ebc42759a6373e7c79b0cad5751c2f">patch</a>)</li>
        <li>3.1.8 (<a href="https://github.com/nautobot/nautobot/commit/e6ff20d50e0759135c6d278e7b2ceec56ed9b3c8">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2026-44798

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>May 7, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with access to add/change a GitRepository record could use the REST API to directly set the <code>current_head</code> field on the record, which was not intended to be user-editable. Doing so could cause Nautobot's local clone(s) of the relevant repository to checkout a commit other than the latest commit on the specified <code>branch</code> (resulting in misleading state), or potentially to be unable to make use of the repository at all (until manually remediated) due to the <code>current_head</code> pointing to a nonexistent commit hash or malformed value.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-p3hx-pwf3-j8wr">GHSA-p3hx-pwf3-j8wr</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.33</li>
        <li>&ge;3.0.0, &lt;3.1.2</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.33 (<a href="https://github.com/nautobot/nautobot/commit/9deddfc91ad9260ad17b5e20084e9e2d15be3609">patch</a>)</li>
        <li>3.1.2 (<a href="https://github.com/nautobot/nautobot/commit/c46f97040b2bde4320be36b23577f19a8bcbd8c3">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2026-44797

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>May 7, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot's Webhook data model and associated feature set could be configured by users with sufficient access to perform requests to various hosts and IP addresses that should not be permitted, allowing for various behaviors similar to server-side request forgery (SSRF).</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-c35q-vxrp-ph26">GHSA-c35q-vxrp-ph26</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.33</li>
        <li>&ge;3.0.0, &lt;3.1.2</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.33 (<a href="https://github.com/nautobot/nautobot/commit/16aa4aa9796ab7a31c4d615ec945e1f16d8c77c4">patch</a>)</li>
        <li>3.1.2 (<a href="https://github.com/nautobot/nautobot/commit/7324c8f0d8c7245fbc691e15d729adc2d2707d08">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2026-44796

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>May 7, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Nautobot UI object-bulk-rename endpoints (for example, <code>/dcim/interfaces/rename/</code>) were vulnerable to application-wide denial of service via maliciously crafted regular expressions in the find field in combination with the <code>use_regex</code> flag.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-qrpw-gjvh-x5gm">GHSA-qrpw-gjvh-x5gm</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.33</li>
        <li>&ge;3.0.0, &lt;3.1.2</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.33 (<a href="https://github.com/nautobot/nautobot/commit/c2b766966d814a7141f62c7bc90c85fefb7892ee">patch</a>)</li>
        <li>3.1.2 (<a href="https://github.com/nautobot/nautobot/commit/5a30d0916953afbeedd24a784709e762cc3879cd">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2026-44794

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>May 7, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>In the case of inter-object references via GenericForeignKey (a pattern allowing an object to reference another object that may belong to one of several different "content types" or database tables), when creating or updating an object containing a GenericForeignKey, Nautobot's REST API failed to enforce user "view" permissions when determining whether a given reference to another object would be valid.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-wpxj-44w3-2j6x">GHSA-wpxj-44w3-2j6x</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.33</li>
        <li>&ge;3.0.0, &lt;3.1.2</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.33 (<a href="https://github.com/nautobot/nautobot/commit/9918bdb9bcf1eb42cda72c344f420a64ef7665f1">patch</a>)</li>
        <li>3.1.2 (<a href="https://github.com/nautobot/nautobot/commit/36cde7148a207234de6212ec074f321dbc9d1b5b">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2026-34203

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>March 30, 2026</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>User creation and editing via the REST API failed to apply the password validation rules defined by Django's <code>AUTH_PASSWORD_VALIDATORS</code> setting (which defaults to an empty list, i.e., no specific rules, but can be configured in Nautobot's <code>nautobot_config.py</code> to apply various rules if desired). This could potentially allow for the creation or modification of users to have passwords that are weak or otherwise do not comply with configured standards.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-xmpv-j7p2-j873">GHSA-xmpv-j7p2-j873</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;2.4.30</li>
        <li>&ge;3.0.0, &lt;3.0.10</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.4.30 (<a href="https://github.com/nautobot/nautobot/pull/8779">patch</a>)</li>
        <li>3.0.10 (<a href="https://github.com/nautobot/nautobot/pull/8778">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2025-49142

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>June 9, 2025</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Due to insufficient security configuration of the Jinja2 templating feature used in computed fields, custom links, etc. in Nautobot:
      <ol>
        <li>A malicious user could configure this feature set in ways that could expose the value of Secrets defined in Nautobot when the templated content is rendered.</li>
        <li>A malicious user could configure this feature set in ways that could call Python APIs to modify data within Nautobot when the templated content is rendered, bypassing the object permissions assigned to the viewing user.</li>
      </ol>
    </td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-wjw6-95h5-4jpx">GHSA-wjw6-95h5-4jpx</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;1.6.32</li>
        <li>&ge;2.0.0, &lt;2.4.10</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.32 (<a href="https://github.com/nautobot/nautobot/commit/1c59263fa0284b7ad5293292c60ed03725a4603f">patch</a>)</li>
        <li>2.4.10 (<a href="https://github.com/nautobot/nautobot/commit/a8356bc06642de9c7e6b71a8c89bea6f8a86702b">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2025-49143

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>June 9, 2025</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Files uploaded by users to Nautobot's <code>MEDIA_ROOT</code> directory, including DeviceType image attachments as well as images attached to a Location, Device, or Rack, are served to users via a URL endpoint that was not enforcing user authentication. As a consequence, such files can be retrieved by anonymous users who know or can guess the correct URL for a given file.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-rh67-4c8j-hjjh">GHSA-rh67-4c8j-hjjh</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;1.6.32</li>
        <li>&ge;2.0.0, &lt;2.4.10</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.32 (<a href="https://github.com/nautobot/nautobot/commit/d99a53b065129cff3a0fa9abe7355a9ef1ad4c95">patch</a>)</li>
        <li>2.4.10 (<a href="https://github.com/nautobot/nautobot/commit/9c892dc300429948a4714f743c9c2879d8987340">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2024-36112

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>May 28, 2024</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with permissions to view Dynamic Group records can use the Dynamic Group detail UI view and/or the Dynamic Group Members REST API view to list the objects that are members of a given Dynamic Group. Nautobot failed to restrict these listings based on the member object permissions - for example a Dynamic Group of Device objects would list all Devices that it contains, regardless of the user's <code>dcim.view_device</code> permissions or lack thereof.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-qmjf-wc2h-6x3q">GHSA-qmjf-wc2h-6x3q</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;1.3.0, &lt;1.6.23</li>
        <li>&ge;2.0.0, &lt;2.2.5</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.23 (<a href="https://github.com/nautobot/nautobot/commit/3a63aa1327f943b2ac8452757ea2e4d403387ad6">patch</a>)</li>
        <li>2.2.5 (<a href="https://github.com/nautobot/nautobot/commit/4d1ff2abe2775b0a6fb16e6d1d503a78226a6f8e">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2024-34707

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>May 13, 2024</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A Nautobot user with admin privileges can modify the <code>BANNER_TOP</code>, <code>BANNER_BOTTOM</code>, and/or <code>BANNER_LOGIN</code> configuration settings to inject arbitrary HTML, potentially exposing Nautobot users to security issues such as cross-site scripting (stored XSS).</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-r2hr-4v48-fjv3">GHSA-r2hr-4v48-fjv3</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;1.6.22</li>
        <li>&ge;2.0.0, &lt;2.2.4</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.22 (<a href="https://github.com/nautobot/nautobot/commit/4f0a66bd6307bfe0e0acb899233e0d4ad516f51c">patch</a>)</li>
        <li>2.2.4 (<a href="https://github.com/nautobot/nautobot/commit/f640aedc69c848d3d1be57f0300fc40033ff6423">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2024-32979

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>April 30, 2024</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Due to improper handling and escaping of user-provided query parameters, a maliciously crafted Nautobot URL could potentially be used to execute a Reflected Cross-Site Scripting (Reflected XSS) attack against users.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-jxgr-gcj5-cqqg">GHSA-jxgr-gcj5-cqqg</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;1.5.0, &lt;1.6.20</li>
        <li>&ge;2.0.0, &lt;2.2.3</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.20 (<a href="https://github.com/nautobot/nautobot/commit/2ea5797ea43646d5d8b29433e4c707b5a9758146">patch</a>)</li>
        <li>2.2.3 (<a href="https://github.com/nautobot/nautobot/commit/42440ebd9b381534ad89d62420ebea00d703d64e">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2024-29199

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>March 25, 2024</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A number of Nautobot URL endpoints were found to be improperly accessible to unauthenticated (anonymous) users and therefore could potentially disclose sensitive information.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-m732-wvh2-7cq4">GHSA-m732-wvh2-7cq4</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;1.6.16</li>
        <li>&ge;2.0.0, &lt;2.1.9</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.16 (<a href="https://github.com/nautobot/nautobot/commit/2fd95c365f8477b26e06d60b999ddd36882d5750">patch</a>)</li>
        <li>2.1.9 (<a href="https://github.com/nautobot/nautobot/commit/dd623e6c3307f48b6357fcc91925bcad5192abfb">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2024-23345

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>January 22, 2024</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Due to inadequate input sanitization, user-editable fields that support Markdown rendering of their contents could potentially be susceptible to cross-site scripting (XSS) attacks via maliciously crafted data.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-v4xv-795h-rv4h">GHSA-v4xv-795h-rv4h</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;1.6.10</li>
        <li>&ge;2.0.0, &lt;2.1.2</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.10 (<a href="https://github.com/nautobot/nautobot/commit/64312a4297b5ca49b6cdedf477e41e8e4fd61cce">patch</a>)</li>
        <li>2.1.2 (<a href="https://github.com/nautobot/nautobot/commit/17effcbe84a72150c82b138565c311bbee357e80">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2023-51649

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>December 22, 2023</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>When submitting a Job to run via a Job Button, only the model-level permission was checked (i.e., does the user have permission to run Jobs in general?). Object-level permissions (i.e., does the user have permission to run this specific Job?) were not enforced, possibly allowing a user to run JobButton Jobs that they should not be permitted to run.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-vf5m-xrhm-v999">GHSA-vf5m-xrhm-v999</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;1.5.14, &lt;1.6.8</li>
        <li>&ge;2.0.0, &lt;2.1.0</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.8 (<a href="https://github.com/nautobot/nautobot/commit/d33d0c15a36948c45244e5b5e10bc79b8e62de7f">patch</a>)</li>
        <li>2.1.0 (<a href="https://github.com/nautobot/nautobot/commit/3d964f996f4926126c1d7853ca87b2ff475997a2">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2023-50263

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>December 12, 2023</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Unauthenticated (anonymous) users who know the name of a specific file uploaded as a Job input can potentially download the contents of that file from Nautobot.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-75mc-3pjc-727q">GHSA-75mc-3pjc-727q</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;1.1.0, &lt;1.6.7</li>
        <li>&ge;2.0.0, &lt;2.0.6</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.7 (<a href="https://github.com/nautobot/nautobot/commit/7c4cf3137f45f1541f09f2f6a7f8850cd3a2eaee">patch</a>)</li>
        <li>2.0.6 (<a href="https://github.com/nautobot/nautobot/commit/458280c359a4833a20da294eaf4b8d55edc91cee">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2023-48705

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>November 21, 2023</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>A user with permission to create or edit custom links, job buttons, and/or computed fields could potentially inject a malicious payload, such as JavaScript code or cross-site scripting (XSS).</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-cf9f-wmhp-v4pr">GHSA-cf9f-wmhp-v4pr</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;1.6.6</li>
        <li>&ge;2.0.0, &lt;2.0.5</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.6.6 (<a href="https://github.com/nautobot/nautobot/commit/362850f5a94689a4c75e3188bf6de826c3b012b2">patch</a>)</li>
        <li>2.0.5 (<a href="https://github.com/nautobot/nautobot/commit/54abe23331b6c3d0d82bf1b028c679b1d200920d">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2023-46128

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>October 24, 2023</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Certain REST API endpoints, in combination with the ?depth=<N> query parameter, could expose hashed user passwords as stored in the database to any authenticated user with access to these endpoints.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-r2hw-74xv-4gqp">GHSA-r2hw-74xv-4gqp</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&ge;2.0.0, &lt;2.0.3</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>2.0.3 (<a href="https://github.com/nautobot/nautobot/commit/1ce8e5c658a075c29554d517cd453675e5d40d71">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>

## CVE-2023-25657

<!-- pyml disable-next-line no-inline-html -->
<table>
  <tr>
    <th>Disclosure&nbsp;Date</th>
    <td>February 21, 2023</td>
  </tr>
  <tr>
    <th>Summary</th>
    <td>Lack of environment sandboxing in Jinja2 template rendering of user-authored data (computed fields, custom links, export templates, etc.) could potentially result in remote code execution.</td>
  </tr>
  <tr>
    <th>Full&nbsp;Description</th>
    <td><a href="https://github.com/nautobot/nautobot/security/advisories/GHSA-8mfq-f5wj-vw5m">GHSA-8mfq-f5wj-vw5m</a></td>
  </tr>
  <tr>
    <th>Affected&nbsp;Versions</th>
    <td>
      <ul>
        <li>&lt;1.5.7</li>
      </ul>
    </td>
  </tr>
  <tr>
    <th>Patched&nbsp;Versions</th>
    <td>
      <ul>
        <li>1.5.7 (<a href="https://github.com/nautobot/nautobot/commit/14ec554890ddf9cce6be7dff173ecb0bd9f46793">patch</a>)</li>
      </ul>
    </td>
  </tr>
</table>
