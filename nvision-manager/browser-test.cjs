// Optional end-to-end test with Playwright, system Chromium and synthetic MP4.
const {chromium} = require("playwright");
const {spawn, execFileSync} = require("node:child_process");
const {mkdtempSync, readFileSync, rmSync} = require("node:fs");
const {once} = require("node:events");
const {createHash} = require("node:crypto");
const {join} = require("node:path");
const assert = require("node:assert/strict");

async function run() {
  const dataDir = mkdtempSync(join(__dirname, "browser-test-"));
  const manager = spawn("python3", [join(__dirname, "manager.py"), "--data", dataDir, "serve", "--port", "0"],
                        {stdio:["ignore","pipe","inherit"]});
  let browser;
  try {
    const [line] = await once(manager.stdout,"data");
    const origin = new URL(line.toString().trim().split(" ").at(-1)).origin;
    const path = join(dataDir, "video.mp4");
    execFileSync("ffmpeg", ["-v","error","-f","lavfi","-i","testsrc2=size=704x480:rate=3","-t","4",
                            "-c:v","libx264","-b:v","238k","-g","6","-threads","2",path]);
    const body = readFileSync(path);
    const sha = createHash("sha256").update(body).digest("hex");
    browser = await chromium.launch({executablePath:process.env.CHROMIUM || "/usr/bin/chromium",
      args:["--disable-background-networking","--disable-component-update","--disable-sync"]});
    const page = await browser.newPage({viewport:{width:1360,height:900}});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror",err => errors.push(err.message));
    page.on("console",msg => { if (msg.type() === "error") console.error(msg.text()); });
    await page.route("**/*",route => route.request().url().startsWith(origin+"/") ? route.continue() : route.abort());
    const shot = async name => {
      if (process.env.SCREENSHOTS) await page.screenshot({path:join(__dirname, ".check-" + name + ".png"),fullPage:true});
    };
    await page.goto(origin);
    await shot("login");
    await page.fill("#key", readFileSync(join(dataDir,"operator.key"),"utf8").trim());
    await page.click("#loginForm button");
    await page.click("#first");
    await page.fill("#newName","West Annex");
    await page.click("#confirm");
    await page.waitForSelector("#code");
    const code = await page.inputValue("#code");
    await page.click("#cancel");
    const claim = await fetch(origin+"/v1/claim", {method:"POST",headers:{"Content-Type":"application/json"},
                                                  body:JSON.stringify({code})});
    const {token} = await claim.json();
    const auth = {Authorization:"Bearer " + token};
    const now = Date.now();
    const cameras = ["front","yard","entrance"].map((id,i)=>({
      id, state:i===2?"offline":"recording", queued_clips:i===1?3:0, queued_bytes:i===1?1500000:0,
      dropped_clips:i===2?2:0,last_capture_ms:i===2?null:now
    }));
    assert.equal((await fetch(origin+"/v1/heartbeat",{method:"POST",headers:{...auth,"Content-Type":"application/json"},
                                                     body:JSON.stringify({cameras})})).status,200);
    for (const offset of [4,8,12,35,39,43,47]) {
      const upload = await fetch(origin+"/v1/segments/front/"+(now-offset*1000)+"/"+sha,{
        method:"PUT",headers:{...auth,"Content-Type":"video/mp4","X-Duration-Ms":"4000"},body
      });
      assert.equal(upload.status,201);
    }
    await page.click("#reload");
    await page.getByRole("button",{name:/front Recording/}).click();
    await page.locator("#clips button").first().click();
    await page.waitForFunction(() => document.querySelector("video").currentTime > 0);
    await page.locator("video").evaluate(v=>v.pause());
    assert.equal(await page.locator("#clips .gap").count(),1);
    await shot("archive");
    await page.fill("#until","2020-01-01T00:00");
    await page.click("#search button:first-of-type");
    await page.waitForSelector("#latest");
    assert.equal(await page.locator("#clips button").count(),0);
    await page.click("#latest");
    await page.waitForSelector("#clips button");
    assert.equal(await page.locator("#clips button").count(),7);
    await page.locator("#clips button").first().click();
    await page.waitForFunction(() => document.querySelector("video").currentTime > 0);
    await page.locator("video").evaluate(v=>v.pause());
    for (const width of [1024,768,390,320]) {
      await page.setViewportSize({width,height:860});
      await shot(String(width));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth), "overflow at "+width);
    }
    await page.click("#add");
    await page.fill("#newName","Second site");
    await page.click("#confirm");
    await page.waitForSelector("#code");
    await page.click("#cancel");
    await page.waitForSelector("#archive",{state:"hidden"});
    assert.equal(await page.locator("video").getAttribute("src"),null);
    await page.getByRole("button",{name:"West Annex"}).click();
    await page.click("#revoke");
    await page.click("#confirm");
    await page.waitForSelector("#state .revoked");
    await page.click("#pair");
    await page.click("#confirm");
    await page.waitForSelector("#code");
    assert.notEqual(await page.inputValue("#code"), code);
    await page.click("#cancel");
    await page.click("#logout");
    await page.waitForSelector("#login");
    assert.equal(await page.inputValue("#key"),"");
    assert.deepEqual(errors,[]);
    console.log("Browser sign-in, claim, camera status, playback, responsive widths, site switch, revoke, reissue and lock passed.");
  } finally {
    if (browser) await browser.close();
    if (manager.exitCode===null) { manager.kill(); await once(manager,"exit"); }
    rmSync(dataDir,{recursive:true,force:true});
  }
}
run().catch(error=>{console.error(error);process.exitCode=1;});
