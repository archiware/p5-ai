#!/bin/bash
# p5-connect.sh – sets up an AI assistant's access to an Archiware P5 server.
#
# Asks for address, P5 user and password (password hidden), writes the access
# file (default: ~/.p5netrc) readable only by the user, and checks the connection
# right away. An existing file is replaced only after the login has worked.
#
# Usage:  bash p5-connect.sh [--file PATH] [--url ADDRESS]
#
# File format (read by P5-AI-Basics.md):
#   # url http://<Host>:<Port>
#   machine <Host> login "<user>" password "<password>"

set -u

TARGET="$HOME/.p5netrc"
URL_ARG=""
DEFAULT_URL="http://127.0.0.1:8000"

while [ $# -gt 0 ]; do
    case "$1" in
        --file) TARGET="${2:-}"; shift 2 ;;
        --url)  URL_ARG="${2:-}"; shift 2 ;;
        -h|--help)
            sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $1 (help: --help)"; exit 2 ;;
    esac
done

[ -t 0 ] || { echo "Please run this in a terminal."; exit 1; }

if [ -z "$TARGET" ]; then echo "The path after --file is missing."; exit 2; fi
TARGET_DIR=$(dirname "$TARGET")
if [ ! -d "$TARGET_DIR" ]; then
    echo "The folder $TARGET_DIR does not exist."; exit 1
fi
if ! command -v curl >/dev/null 2>&1; then
    echo "curl is not installed. Without curl the AI cannot reach P5."; exit 1
fi

TMP=""
cleanup() { [ -n "$TMP" ] && rm -f "$TMP"; }
trap cleanup EXIT
trap 'echo; echo "Cancelled. Nothing was changed."; exit 130' INT TERM

echo
echo "=== Set up access to Archiware P5 ==="
echo "The password is not shown and is stored only in $TARGET,"
echo "which only you can read."
echo

if [ -e "$TARGET" ]; then
    printf "There is already an access file (%s). Replace it? [y/N] " "$TARGET"
    read -r a
    case "$a" in y|Y|yes|Yes|YES) ;; *) echo "Nothing changed."; exit 0 ;; esac
    echo "(The old file stays until the new login has worked.)"
    echo
fi

ask_url() {
    if [ -n "$URL_ARG" ]; then
        RAW="$URL_ARG"; URL_ARG=""
    else
        echo "Address of the P5 server. If P5 runs on this computer, just press Enter."
        printf "Address [%s]: " "$DEFAULT_URL"
        read -r RAW
        [ -z "$RAW" ] && RAW="$DEFAULT_URL"
    fi
    RAW=$(printf '%s' "$RAW" | tr -d '[:space:]')
    case "$RAW" in http://*|https://*) ;; *) RAW="http://$RAW" ;; esac
    SCHEME=${RAW%%://*}
    REST=${RAW#*://}
    HOSTPORT=${REST%%/*}            # cut off the path
    HOSTPORT=${HOSTPORT##*@}        # remove a login in the URL
    case "$HOSTPORT" in
        \[*\]*) HOST=${HOSTPORT#\[}; HOST=${HOST%%\]*} ;;   # IPv6 [::1]:8000
        *)      HOST=${HOSTPORT%%:*} ;;
    esac
    if [ -z "$HOST" ]; then echo "The address contains no host name."; return 1; fi
    URL="$SCHEME://$HOSTPORT"
    if [ "$SCHEME" = "http" ]; then
        case "$HOST" in
            127.0.0.1|localhost|::1) ;;
            *) echo "Note: With http:// the password is sent over the network unencrypted."
               echo "      If the P5 server offers HTTPS, better use https://." ;;
        esac
    fi
    return 0
}

ask_user() {
    printf "P5 user [admin]: "
    read -r P5USER
    [ -z "$P5USER" ] && P5USER="admin"
}

ask_pass() {
    P5PASS=""
    while [ -z "$P5PASS" ]; do
        printf "Password (not shown): "
        read -r -s P5PASS || { echo; exit 1; }
        echo
        [ -z "$P5PASS" ] && echo "The password must not be empty."
    done
}

# Quote a value for netrc (curl 7.84 or later): escape \ and ".
q() { local v=$1; v=${v//\\/\\\\}; v=${v//\"/\\\"}; printf '"%s"' "$v"; }

write_tmp() {
    [ -n "$TMP" ] && rm -f "$TMP"
    TMP=$(mktemp "$TARGET_DIR/.p5netrc.XXXXXX") || { echo "Cannot write to $TARGET_DIR."; exit 1; }
    chmod 600 "$TMP"
    printf '# url %s\nmachine %s login %s password %s\n' "$URL" "$HOST" "$(q "$P5USER")" "$(q "$P5PASS")" > "$TMP"
}

# Checks the connection. Result in RESULT: ok | auth | url | net | tls | other
test_conn() {
    echo "Checking the connection to $URL ..."
    local out rc code body
    out=$(curl -sS -m 15 --netrc-file "$TMP" -w '\n%{http_code}' "$URL/rest/v1/general/srvinfo" 2>&1)
    rc=$?
    if [ $rc -ne 0 ]; then
        case $rc in
            6)  echo "ERROR: The host '$HOST' is unknown. Is the address spelled correctly?"; RESULT=url ;;
            7)  echo "ERROR: No connection to $URL. Is P5 running, and is the port right?"; RESULT=url ;;
            28) echo "ERROR: $URL does not answer (timeout). Network or firewall?"; RESULT=net ;;
            35|51|58|60)
                echo "ERROR: Problem with the server's HTTPS certificate."
                echo "       Usually a self-signed certificate. The administrator has to solve this."
                RESULT=tls ;;
            *)  echo "ERROR: Connection failed (curl $rc): $(printf '%s' "$out" | head -1)"; RESULT=other ;;
        esac
        return
    fi
    code=$(printf '%s' "$out" | tail -n 1)
    body=$(printf '%s' "$out" | sed '$d')
    case "$code" in
        200)
            VERS=$(printf '%s' "$body" | sed -n 's/.*"lexxvers": *"\([^"]*\)".*/\1/p' | head -1)
            SHOST=$(printf '%s' "$body" | sed -n 's/.*"hostname": *"\([^"]*\)".*/\1/p' | head -1)
            if [ -z "$VERS" ]; then
                echo "ERROR: $URL answers, but not like a P5 server. Is the port right?"
                RESULT=url
            else
                RESULT=ok
            fi ;;
        401|403)
            echo "ERROR: Login refused. Wrong user or password."; RESULT=auth ;;
        400)
            # P5 8.1 reports a wrong login with 400 and this text instead of 401.
            if printf '%s' "$body" | grep -qi 'wrong username or password'; then
                echo "ERROR: Login refused. Wrong user or password."; RESULT=auth
            else
                echo "ERROR: The server answers with HTTP 400: $(printf '%s' "$body" | head -1)"; RESULT=other
            fi ;;
        404)
            echo "ERROR: There is no P5 REST API at $URL. Is the port right?"; RESULT=url ;;
        *)
            echo "ERROR: The server answers with HTTP $code."; RESULT=other ;;
    esac
}

ask_url || exit 1
ask_user
ask_pass

while :; do
    write_tmp
    test_conn
    if [ "$RESULT" = ok ]; then
        mv -f "$TMP" "$TARGET" && TMP=""
        chmod 600 "$TARGET"
        echo
        echo "Connected to P5 $VERS on ${SHOST:-$HOST}."
        echo "The access file is saved: $TARGET"
        echo "You can close this window and tell the AI that you are connected."
        exit 0
    fi
    echo
    case "$RESULT" in
        auth) printf "[P]assword again, [U]ser and password, [A]ll again, [Q]uit? [P] "; def=p ;;
        *)    printf "[A]ll again, [T]ry again, [Q]uit? [A] "; def=a ;;
    esac
    read -r a; [ -z "$a" ] && a=$def
    case "$a" in
        p|P) ask_pass ;;
        u|U) ask_user; ask_pass ;;
        a|A) ask_url || continue; ask_user; ask_pass ;;
        t|T) ;;
        *)   echo "Nothing changed."; exit 1 ;;
    esac
done
