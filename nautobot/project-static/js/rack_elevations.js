const window_ls_rack_device_image_display_key = 'rack_elevation_device_image';

let default_rackview_image_state = true;

if (window.localStorage.getItem(window_ls_rack_device_image_display_key) != null) {
    default_rackview_image_state = (window.localStorage.getItem(window_ls_rack_device_image_display_key) == 'true');
}

function set_rack_device_image_state(display_image) {
    // First, store the state in the `selected` attribute of the "Show Images" button, and switch the button's checkbox icon to match.
    const toggle_button = document.querySelector('button.toggle-images')
    const toggle_button_icon_classList = toggle_button.querySelector('.mdi').classList;
    toggle_button.setAttribute('selected', display_image);
    toggle_button_icon_classList[(display_image && 'add') || 'remove']('mdi-checkbox-marked-circle-outline');
    toggle_button_icon_classList[(display_image && 'remove') || 'add']('mdi-checkbox-blank-circle-outline');

    // Next update the already-loaded rack elevations to match desired state
    document.querySelectorAll('.rack_elevation').forEach((rack_elevation) => {
        set_rack_device_image_display(rack_elevation, display_image);
    })

    // Update the "Save SVG" links to match the presented state
    document.querySelectorAll('.rack_elevation_save_svg_link').forEach((link_el) => {
        const the_url = new URL(link_el.getAttribute('href'), window.location.href);
        the_url.searchParams.set('include_images', display_image);
        link_el.setAttribute('href', the_url);
    })

    // Store the new state in default_rackview_image_state, so that the htmx:afterSwap handler applies it to the rack elevations that load later.
    default_rackview_image_state = display_image;

    // Save our current preference for state in localStorage for future use
    window.localStorage.setItem(window_ls_rack_device_image_display_key, display_image.toString());
}

function set_rack_device_image_display(rack_elevation, display_image) {
    if (display_image) {
        rack_elevation.querySelectorAll('.device-image').forEach((image) => image.classList.remove('hidden'));
    } else {
        rack_elevation.querySelectorAll('.device-image').forEach((image) => image.classList.add('hidden'));
    }
}

// When the user clicks the "Show Images" button, show or hide the device images in all rack elevations.
document.querySelector('button.toggle-images').addEventListener('click', (e) => {
    set_rack_device_image_state(!(e.currentTarget.getAttribute('selected') == 'true'));
    return false;
});

// Key for localStorage to store preferred state for device name presentation
const window_ls_rack_device_fullname_display_key = 'rack_elevation_device_fullname';

// Default device name presentation: show untruncated name
let default_rackview_fullname_state = true;

// Pickup any local storage setting that may override default state above if set
if(window.localStorage.getItem(window_ls_rack_device_fullname_display_key) != null) {
    default_rackview_fullname_state = (window.localStorage.getItem(window_ls_rack_device_fullname_display_key) == 'true');
}

// Master function to update button, SVG links, and rack elevations to match provided state
function set_rack_device_fullname_state(display_fullname) {

    // First we update the button and stored state on button
    const toggle_button = document.querySelector('button.toggle-fullname')
    const toggle_button_icon_classList = toggle_button.querySelector('.mdi').classList;
    toggle_button.setAttribute('selected', display_fullname);
    toggle_button_icon_classList[(display_fullname && 'add') || 'remove']('mdi-checkbox-marked-circle-outline');
    toggle_button_icon_classList[(display_fullname && 'remove') || 'add']('mdi-checkbox-blank-circle-outline');

    // Next update the already-loaded rack elevations to match desired state
    document.querySelectorAll('.rack_elevation').forEach((rack_elevation) => {
        set_rack_device_fullname_display(rack_elevation, display_fullname);
    })

    // Update the "Save SVG" links to match the presented state
    document.querySelectorAll('.rack_elevation_save_svg_link').forEach((link_el) => {
        const the_url = new URL(link_el.getAttribute('href'), window.location.href);
        the_url.searchParams.set('display_fullname', display_fullname);
        link_el.setAttribute('href', the_url);
    })

    // Store the new state in default_rackview_fullname_state, so that the htmx:afterSwap handler applies it to the rack elevations that load later.
    default_rackview_fullname_state = display_fullname;

    // Save our current preference for state in localStorage for future use
    window.localStorage.setItem(window_ls_rack_device_fullname_display_key, display_fullname.toString());
}

// Given a object.rack_elevation (with nested SVG), update text fields display to given state
function set_rack_device_fullname_display(rack_elevation, display_fullname) {
    /**
     * set_device_text_display_state: A function generator function
     * Because we must pass a function to forEach to apply to each text element (JavaScript doesn't have sugar like jQuery does)
     * however we want to either conditionally add or remove the hidden class, we can on-the-fly change how this function will behave
     * forEach expects a function signature of function(element){}
     *
     * This function returns a function with that signature.
     *
     * This saves us from having to create two functions to either add or remove the hidden class.
     */
    function set_device_text_display_state(state) {
        return (text_element) => {
            const method = (state && 'remove') || 'add';
            text_element.classList[method]('hidden');
        }
    }

    rack_elevation.querySelectorAll('.rack-device-fullname').forEach(set_device_text_display_state(display_fullname));
    rack_elevation.querySelectorAll('.rack-device-shortname').forEach(set_device_text_display_state(!display_fullname));
}

// Fullname toggle button click event trigger
document.querySelector('button.toggle-fullname').addEventListener('click', (e) => {
    set_rack_device_fullname_state(!(e.currentTarget.getAttribute('selected') == 'true'));
    return false;
});

// Ensure fullname toggle button and links are in right state once painted to user
document.addEventListener('DOMContentLoaded', () => {
    set_rack_device_fullname_state(default_rackview_fullname_state);
    set_rack_device_image_state(default_rackview_image_state);
});

// HTMX loads each rack elevation SVG lazily, so after swapping an SVG into the page,
// show its full or short device names according to default_rackview_fullname_state.
document.addEventListener('htmx:afterSwap', (event) => {
    if (event.detail?.elt?.classList.contains('rack_elevation')) {
        set_rack_device_fullname_display(event.detail.elt, default_rackview_fullname_state);
        set_rack_device_image_display(event.detail.elt, default_rackview_image_state);
    }
});

document.addEventListener('htmx:responseError', (event) => {
    if (event.detail?.elt?.classList.contains('rack_elevation')) {
        const rack_name = event.detail.elt.getAttribute('data-nb-rack-name');
        const rack_face = event.detail.elt.getAttribute('data-nb-rack-face');
        const device_list_url = event.detail.elt.getAttribute('data-nb-device-list-url');

        const errorContainer = document.createElement('div');
        errorContainer.setAttribute('style', 'white-space: wrap; text-align: center;');

        const errorMessage = document.createElement('div');
        errorMessage.textContent = `The ${rack_face} elevation of rack ${rack_name} could not be displayed.`;
        errorContainer.appendChild(errorMessage);

        const alternateLink = document.createElement('a');
        alternateLink.href = device_list_url;
        alternateLink.textContent = 'View the devices in this rack as a list instead.';
        errorContainer.appendChild(alternateLink);

        event.detail.elt.children[0].replaceChildren(errorContainer);
    }
});
